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
# 使用 search 而非完整匹配，因為 pyte 會把同一橫排多欄合併成一行
NOISE_PATTERNS = [
    re.compile(r"\? for shortcuts", re.IGNORECASE),
    re.compile(r"ctrl\+[a-z]", re.IGNORECASE),           # ctrl+g / ctrl+r 等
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
    re.compile(r"sonnet\s+\d+[\.\d]*\s*[·•]", re.IGNORECASE),   # Sonnet 4.6 · Claude Pro
    re.compile(r"claude pro\b", re.IGNORECASE),
    re.compile(r"^\s*[─═│╭╮╰╯├┤┬┴┼|]{3,}\s*$"),         # box-drawing 純裝飾行
    re.compile(r"^\s*>\s*$"),                              # 空輸入提示符
    re.compile(r"\bmedium\s*[·•]\s*/effort\b", re.IGNORECASE),
    re.compile(r"\b(low|high|max)\s*[·•]\s*/effort\b", re.IGNORECASE),
]

def _is_noise(text: str) -> bool:
    return any(p.search(text) for p in NOISE_PATTERNS)

# 啟動後忽略前幾秒的輸出（welcome screen）
STARTUP_MUTE_SECONDS = 6
RESTART_DELAY = 5


def _log(msg: str):
    print(f"[Router] {msg}")


class OutputRouter:
    """
    讀取 PTY 輸出，判斷是一般輸出或授權提示，呼叫對應 FastAPI 端點。

    狀態機（簡化版）：
      IDLE    → 收到 PROMPT_END → 送出 /prompt → WAITING
      WAITING → 收到 reply      → 寫回 PTY     → IDLE
      其他行全部累積到 output buffer，定期 flush 到 /output
    """

    def __init__(self, pty: ClaudePtyManager, api_host: str, api_port: int):
        self.pty = pty
        self.api_base = f"http://{api_host}:{api_port}"
        self.renderer = ScreenRenderer()

        self._output_buffer = ""
        self._last_chunk_time = 0.0
        self._pending_prompt: list[str] = []   # 暫存疑似提示的行
        self._state = "IDLE"
        self._start_time = time.monotonic()
        self._last_any_output = time.monotonic()  # 任何非 noise 輸出的最後時間

    def _in_startup_mute(self) -> bool:
        return (time.monotonic() - self._start_time) < STARTUP_MUTE_SECONDS

    async def run(self):
        asyncio.create_task(self._flush_loop())
        _log("OutputRouter 啟動")

        while True:
            chunk = await self.pty.output_queue.get()

            if chunk is None:
                _log("PTY 進程結束，準備重啟")
                await self._post("/output", {"text": f"⚠️ Claude process 已結束，{RESTART_DELAY} 秒後自動重啟…"})
                await asyncio.sleep(RESTART_DELAY)
                self._start_time = time.monotonic()   # 重啟後重設冷卻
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

        # 啟動冷卻期：丟棄所有輸出（避免 welcome screen 噴到 Discord）
        if self._in_startup_mute():
            return

        # UI 裝飾文字直接丟棄
        if _is_noise(stripped):
            _log(f"[NOISE]  {stripped[:80]}")
            return

        # 等待授權中，忽略所有新輸出
        if self._state == "WAITING":
            return

        is_end = bool(PROMPT_END.search(stripped))
        is_option = bool(OPTION_LINE.match(stripped))

        if is_end:
            # 看到 PROMPT_END → 確認為授權提示，連同之前暫存的行一起送出
            self._pending_prompt.append(stripped)
            _log(f"[PROMPT_END] 偵測到授權提示，共 {len(self._pending_prompt)} 行")
            await self._flush_output()        # 先把輸出 buffer 清空
            await self._dispatch_prompt()
        elif is_option:
            # 選項行：暫存，等 PROMPT_END 確認
            self._pending_prompt.append(stripped)
            _log(f"[OPTION]  {stripped[:60]}")
        else:
            # 一般輸出
            if self._pending_prompt:
                # 之前暫存的選項行沒等到 PROMPT_END → 視為一般輸出
                _log(f"[PENDING→OUTPUT] 暫存 {len(self._pending_prompt)} 行轉為一般輸出")
                for l in self._pending_prompt:
                    self._output_buffer += l + "\n"
                self._pending_prompt.clear()

            _log(f"[OUTPUT]  {stripped[:80]}")
            self._output_buffer += stripped + "\n"
            self._last_chunk_time = asyncio.get_event_loop().time()
            self._last_any_output = time.monotonic()

    async def _dispatch_prompt(self):
        prompt_text = "\n".join(self._pending_prompt)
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
        """定期將緩衝區輸出刷新到 Discord，並偵測靜默超時"""
        SILENCE_WARN = 30   # 秒：超過這麼久沒有任何輸出，印警告
        _warned = False
        while True:
            await asyncio.sleep(1.2)
            if self._state == "WAITING":
                continue
            now = asyncio.get_event_loop().time()
            if self._output_buffer.strip() and (now - self._last_chunk_time) >= 0.8:
                _warned = False
                await self._flush_output()

            # 靜默超時偵測（只在冷卻期結束後才計算）
            if not self._in_startup_mute():
                silent_secs = time.monotonic() - self._last_any_output
                if silent_secs > SILENCE_WARN and not _warned and self._state == "IDLE":
                    _log(f"[WARN] Claude Code 已靜默 {silent_secs:.0f} 秒，可能卡在未偵測到的提示")
                    _warned = True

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
