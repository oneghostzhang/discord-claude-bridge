import asyncio
import re
import time

import httpx

from .manager import ClaudePtyManager
from .renderer import ScreenRenderer

# ── 確認提示結束標誌（看到這行才確認是真正的授權提示）─────────
PROMPT_END = re.compile(
    r"esc to cancel|enter to confirm|enter to select|tab to amend",
    re.IGNORECASE,
)

# ── 選項行（數字清單）──────────────────────────────────────────
OPTION_LINE = re.compile(r"^\s*[>\*]?\s*\d+[\.\)]\s+\S")

# ── Claude Code UI 裝飾文字，直接丟棄 ─────────────────────────
# 使用 search，因為 pyte 會把同一橫排多欄合併成一行
NOISE_PATTERNS = [
    re.compile(r"\? for shortcuts", re.IGNORECASE),
    re.compile(r"ctrl\+[a-z]", re.IGNORECASE),
    re.compile(r"\btab to (amend|autocomplete)", re.IGNORECASE),
    re.compile(r"auto-updating", re.IGNORECASE),
    re.compile(r"experimental\s*[·•]", re.IGNORECASE),
    re.compile(r"inbound messages will be", re.IGNORECASE),
    re.compile(r"listening for channel messages", re.IGNORECASE),
    re.compile(r"restart claude code without", re.IGNORECASE),
    re.compile(r"prompt injection risk", re.IGNORECASE),
    re.compile(r"claude code has switched", re.IGNORECASE),
    re.compile(r"run `claude install", re.IGNORECASE),
    re.compile(r"mcp server failed", re.IGNORECASE),
    re.compile(r"tips for getting started", re.IGNORECASE),
    re.compile(r"run /init to create", re.IGNORECASE),
    re.compile(r"welcome back", re.IGNORECASE),
    re.compile(r"recent activity", re.IGNORECASE),
    re.compile(r"no recent activity", re.IGNORECASE),
    re.compile(r"sonnet\s+\d+[\.\d]*\s*[·•]", re.IGNORECASE),
    re.compile(r"claude pro\b", re.IGNORECASE),
    re.compile(r"^\s*[─═│╭╮╰╯├┤┬┴┼|]{3,}\s*$"),
    re.compile(r"^\s*>\s*$"),
    re.compile(r"\bmedium\s*[·•]\s*/effort\b", re.IGNORECASE),
    re.compile(r"\b(low|high|max)\s*[·•]\s*/effort\b", re.IGNORECASE),
]

def _is_noise(text: str) -> bool:
    return any(p.search(text) for p in NOISE_PATTERNS)

STARTUP_MUTE_SECONDS = 6
RESTART_DELAY = 5
SILENCE_WARN_SECONDS = 30


def _log(msg: str):
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}][Router] {msg}")


class OutputRouter:
    """
    讀取 PTY 輸出，判斷是一般輸出或授權提示，呼叫對應 FastAPI 端點。

    狀態機：
      IDLE    → 收到 PROMPT_END → WAITING → IDLE
      其他行累積到 output buffer，定期 flush
    """

    def __init__(self, pty: ClaudePtyManager, api_host: str, api_port: int):
        self.pty = pty
        self.api_base = f"http://{api_host}:{api_port}"
        self.renderer = ScreenRenderer()

        self._output_buffer = ""
        self._last_chunk_time = 0.0
        self._pending_prompt: list[str] = []
        self._recent_context: list[str] = []   # 最近 N 行輸出，作為授權提示的上下文
        self._state = "IDLE"
        self._start_time = time.monotonic()
        self._last_any_output: float | None = None  # None = 冷卻期尚未結束

    def _in_startup_mute(self) -> bool:
        return (time.monotonic() - self._start_time) < STARTUP_MUTE_SECONDS

    async def run(self):
        asyncio.create_task(self._flush_loop())
        _log("OutputRouter 啟動，冷卻期 6 秒")

        while True:
            chunk = await self.pty.output_queue.get()

            if chunk is None:
                _log("PTY 進程結束，準備重啟")
                await self._post("/output", {"text": f"⚠️ Claude process 已結束，{RESTART_DELAY} 秒後自動重啟…"})
                await asyncio.sleep(RESTART_DELAY)
                self._start_time = time.monotonic()
                self._last_any_output = None
                self._state = "IDLE"
                self._pending_prompt.clear()
                self._output_buffer = ""
                await self.pty.restart()
                continue

            rendered = self.renderer.feed(chunk)
            if not rendered:
                continue

            for line in rendered.split("\n"):
                await self._route_line(line)

    async def _route_line(self, line: str):
        stripped = line.strip()
        if not stripped:
            return

        # 啟動冷卻期
        if self._in_startup_mute():
            _log(f"[MUTE]   {stripped[:80]}")
            return

        # 冷卻期剛結束，初始化靜默計時器
        if self._last_any_output is None:
            self._last_any_output = time.monotonic()
            _log("冷卻期結束，開始正常路由")

        # RAW log：記錄所有從 pyte 出來的行（過濾前）
        _log(f"[RAW]    {stripped[:100]}")

        # PROMPT_END 優先判斷（避免被 NOISE 過濾器吃掉）
        is_end = bool(PROMPT_END.search(stripped))

        # UI 裝飾文字直接丟棄（但 PROMPT_END 行不丟棄）
        if not is_end and _is_noise(stripped):
            _log(f"[NOISE]  ↑ 上行被過濾")
            return

        # 等待授權中
        if self._state == "WAITING":
            _log("[WAITING] 忽略上行（等待授權中）")
            return

        is_option = bool(OPTION_LINE.match(stripped))

        if is_end:
            self._pending_prompt.append(stripped)
            _log(f"[PROMPT_END] 偵測到授權提示，共 {len(self._pending_prompt)} 行")
            await self._flush_output()
            await self._dispatch_prompt()
            self._recent_context.clear()
        elif is_option:
            self._pending_prompt.append(stripped)
            _log(f"[OPTION]  暫存選項行")
        else:
            if self._pending_prompt:
                _log(f"[PENDING→OUTPUT] 暫存 {len(self._pending_prompt)} 行轉為一般輸出")
                for l in self._pending_prompt:
                    self._output_buffer += l + "\n"
                self._pending_prompt.clear()

            _log(f"[OUTPUT]  → 加入緩衝區")
            self._output_buffer += stripped + "\n"
            self._last_chunk_time = asyncio.get_event_loop().time()
            self._last_any_output = time.monotonic()
            # 保留最近 6 行作為授權提示的上下文
            self._recent_context.append(stripped)
            if len(self._recent_context) > 6:
                self._recent_context.pop(0)

    async def _dispatch_prompt(self):
        context = "\n".join(self._recent_context)
        options = "\n".join(self._pending_prompt)
        prompt_text = f"{context}\n\n{options}".strip() if context else options
        self._pending_prompt.clear()
        self._state = "WAITING"
        _log(f"[WAITING] 送出 /prompt，等待用戶授權（最多 300 秒）")

        resp = await self._post("/prompt", {"text": prompt_text}, timeout=310.0)

        if resp:
            data = resp.json()
            if data.get("timeout"):
                _log("[TIMEOUT] 用戶未在時限內回覆，已送出 Ctrl-C")
            else:
                reply = (data.get("reply") or "").strip()
                if reply and reply != "__cancel__":
                    _log(f"[REPLY]   寫入 PTY：{reply!r}")
                    self.pty.write(reply)
                else:
                    _log("[CANCEL]  用戶取消，送出 Ctrl-C")
                    self.pty.sendintr()
        else:
            _log("[ERROR]   /prompt 請求失敗，送出 Ctrl-C")
            self.pty.sendintr()

        self._state = "IDLE"
        self._last_any_output = time.monotonic()
        self.renderer.reset_tracking()
        _log("[IDLE]    授權完成，恢復正常輸出")

    async def _flush_output(self):
        if not self._output_buffer.strip():
            self._output_buffer = ""
            return
        text = self._output_buffer
        self._output_buffer = ""
        _log(f"[FLUSH]   送出 {len(text)} 字元到 Discord")
        await self._post("/output", {"text": f"```\n{text[:1800]}\n```"})

    async def _flush_loop(self):
        _warned = False
        while True:
            await asyncio.sleep(1.2)
            if self._state == "WAITING":
                continue
            now = asyncio.get_event_loop().time()
            if self._output_buffer.strip() and (now - self._last_chunk_time) >= 0.8:
                _warned = False
                await self._flush_output()

            # 靜默超時：只在冷卻期結束且有收過至少一行輸出後才計算
            if self._last_any_output is not None and self._state == "IDLE":
                silent_secs = time.monotonic() - self._last_any_output
                if silent_secs > SILENCE_WARN_SECONDS and not _warned:
                    _log(f"[WARN] Claude Code 已靜默 {silent_secs:.0f} 秒，可能卡在未偵測到的提示")
                    _warned = True
                elif silent_secs <= SILENCE_WARN_SECONDS:
                    _warned = False

    async def _post(
        self, path: str, data: dict, timeout: float = 10.0
    ) -> httpx.Response | None:
        try:
            async with httpx.AsyncClient() as client:
                return await client.post(
                    f"{self.api_base}{path}",
                    json=data,
                    timeout=timeout,
                )
        except Exception as e:
            _log(f"POST {path} 失敗：{e}")
            return None
