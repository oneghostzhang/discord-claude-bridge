import asyncio
import re
import time

import httpx

from .manager import ClaudePtyManager
from .renderer import ScreenRenderer
from logger import get_logger

_logger = get_logger("router")

# ── 確認提示結束標誌（看到這行才確認是真正的授權提示）─────────
PROMPT_END = re.compile(
    r"esc to cancel|enter to confirm|enter to select|tab to amend"
    r"|\(esc\)\s*$",          # Fetch 提示：選項結尾帶 (esc)
    re.IGNORECASE,
)

# ── 選項行（數字清單）──────────────────────────────────────────
# 必須有 > 標記才能開始收集（避免把 Claude 的回答中的數字清單誤判為授權選項）
OPTION_LINE_START = re.compile(r"^\s*[>\*]\s*\d+[\.\)]\s+\S")   # > 開頭才觸發
OPTION_LINE_CONT  = re.compile(r"^\s*[>\*]?\s*\d+[\.\)]\s+\S")  # 已在收集中則寬鬆匹配

# ── 方向鍵序列 ─────────────────────────────────────────────────
_ARROW_DOWN = "\x1b[B"


def _option_to_nav(reply: str) -> str:
    """將選項編號轉換為方向鍵導航序列（不含末尾 Enter，由 pty.write 自動附加）。
    Ink TUI 互動式選單只接受方向鍵 + Enter，直接輸入數字無效。
    選項 1 已預選（> 在第 1 行），故 n-1 次下箭頭即可到達目標選項。
    非數字回覆（如 yes/no 文字）直接傳遞。
    """
    try:
        n = int(reply.strip())
        return _ARROW_DOWN * (n - 1)
    except (ValueError, TypeError):
        return reply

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
    re.compile(r"esc to interrupt", re.IGNORECASE),
    re.compile(r"─+\s*claude code\s*v[\d\.]+", re.IGNORECASE),  # 版本標頭行
]

def _is_noise(text: str) -> bool:
    return any(p.search(text) for p in NOISE_PATTERNS)


# ── 心跳行：更新活動計時器，但不發到 Discord（避免洗版）──────────
# Claude Code extended thinking 的進度指示（前綴符號 + 單一動詞 + 省略號）
# 動詞會輪換（Gallivanting / Grooving / Herding / 其他），用結構性正則一次處理
HEARTBEAT_PATTERNS = [
    # 結構：任意前綴符號 + 單一大寫動詞 + 省略號，可選 (thinking) 或 (Xs · ↓ N tokens · thinking)
    re.compile(r"^.{0,3}\s*[A-Z][a-z]+[…\.]{1,3}\s*(?:\(thinking\))?\s*$"),
    re.compile(r"^.{0,3}\s*[A-Z][a-z]+[…\.]{1,3}\s*\(\d+s\b"),  # Verb... (30s · ↓ 122 tokens · thinking)
    re.compile(r"\(thought for \d+", re.IGNORECASE),
    re.compile(r"^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]\s", re.UNICODE),   # braille spinner
]

def _is_heartbeat(text: str) -> bool:
    return any(p.search(text) for p in HEARTBEAT_PATTERNS)


STARTUP_MUTE_SECONDS = 6
RESTART_DELAY = 5
SILENCE_WARN_SECONDS = 180


def _log(msg: str, level: str = "debug"):
    getattr(_logger, level)(msg)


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
        self._pending_start_time: float = 0.0  # 開始累積 pending 的時間
        self._recent_context: list[str] = []   # 最近 N 行輸出，作為授權提示的上下文
        self._state = "IDLE"
        self._start_time = time.monotonic()
        self._last_any_output: float | None = None  # None = 冷卻期尚未結束

    def _in_startup_mute(self) -> bool:
        return (time.monotonic() - self._start_time) < STARTUP_MUTE_SECONDS

    async def run(self):
        asyncio.create_task(self._flush_loop())
        _log("OutputRouter 啟動，冷卻期 6 秒", "info")

        while True:
            chunk = await self.pty.output_queue.get()

            if chunk is None:
                _log("PTY 進程結束，準備重啟", "warning")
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
            _log("冷卻期結束，開始正常路由", "info")

        # RAW log：記錄所有從 pyte 出來的行（過濾前）
        _log(f"[RAW]    {stripped[:100]}")

        # PROMPT_END 優先判斷（避免被 NOISE 過濾器吃掉）
        is_end = bool(PROMPT_END.search(stripped))

        # UI 裝飾文字直接丟棄（但 PROMPT_END 行不丟棄）
        if not is_end and _is_noise(stripped):
            _log(f"[NOISE]  ↑ 上行被過濾")
            return

        # 心跳行：更新活動計時器但不發到 Discord（例如 Gallivanting 思考進度）
        if not is_end and _is_heartbeat(stripped):
            self._last_any_output = time.monotonic()
            _log(f"[HEARTBEAT] {stripped[:60]}")
            return

        # 等待授權中
        if self._state == "WAITING":
            _log("[WAITING] 忽略上行（等待授權中）")
            return

        # 選項行判斷：需有 > 標記才開始收集；已在收集中則寬鬆匹配
        if self._pending_prompt:
            is_option = bool(OPTION_LINE_CONT.match(stripped))
        else:
            is_option = bool(OPTION_LINE_START.match(stripped))

        if is_end:
            self._pending_prompt.append(stripped)
            _log(f"[PROMPT_END] 偵測到授權提示，共 {len(self._pending_prompt)} 行", "info")
            await self._flush_output()
            await self._dispatch_prompt()
            self._recent_context.clear()
        elif is_option:
            if not self._pending_prompt:
                self._pending_start_time = asyncio.get_event_loop().time()
            self._pending_prompt.append(stripped)
            _log(f"[OPTION]  暫存選項行")
        else:
            if self._pending_prompt:
                # 選項行之間出現非選項行（如 Claude Code 的 "project" 標籤）
                # 繼續暫存等待 PROMPT_END，不要提前 flush
                self._pending_prompt.append(stripped)
                _log(f"[PENDING-CTX] 非選項行暫存（等待 PROMPT_END）")
            else:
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
        _log(f"[WAITING] 送出 /prompt，等待用戶授權（最多 300 秒）", "info")

        resp = await self._post("/prompt", {"text": prompt_text}, timeout=310.0)

        if resp:
            data = resp.json()
            if data.get("timeout"):
                _log("[TIMEOUT] 用戶未在時限內回覆，已送出 Ctrl-C", "warning")
            else:
                reply = (data.get("reply") or "").strip()
                if reply and reply != "__cancel__":
                    nav = _option_to_nav(reply)
                    _log(f"[REPLY]   選項 {reply!r} → 鍵盤序列 {nav!r} + \\r", "info")
                    self.pty.write(nav)
                else:
                    _log("[CANCEL]  用戶取消，送出 Ctrl-C", "info")
                    self.pty.sendintr()
        else:
            _log("[ERROR]   /prompt 請求失敗，送出 Ctrl-C", "error")
            self.pty.sendintr()

        self._state = "IDLE"
        self._last_any_output = time.monotonic()
        self.renderer.reset_tracking()
        _log("[IDLE]    授權完成，恢復正常輸出", "info")

    async def _flush_output(self):
        if not self._output_buffer.strip():
            self._output_buffer = ""
            return
        text = self._output_buffer
        self._output_buffer = ""
        _log(f"[FLUSH]   送出 {len(text)} 字元到 Discord")
        await self._post("/output", {"text": f"```\n{text[:1800]}\n```"})

    def _screen_dump(self) -> str:
        """回傳 pyte 目前畫面的非空行（用於靜默診斷）"""
        lines = [line.rstrip() for line in self.renderer.screen.display]
        non_empty = [l for l in lines if l.strip()]
        return "\n".join(non_empty[-20:])  # 最後 20 行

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

            # 選項暫存逾時：累積超過 2 秒未收到 PROMPT_END，視為一般輸出
            if self._pending_prompt and (now - self._pending_start_time) >= 2.0:
                _log(f"[PENDING→OUTPUT] 選項暫存逾時，{len(self._pending_prompt)} 行轉為一般輸出", "debug")
                for l in self._pending_prompt:
                    self._output_buffer += l + "\n"
                self._pending_prompt.clear()
                self._last_chunk_time = now

            # 靜默超時：只在冷卻期結束且有收過至少一行輸出後才計算
            if self._last_any_output is not None and self._state == "IDLE":
                silent_secs = time.monotonic() - self._last_any_output
                if silent_secs > SILENCE_WARN_SECONDS and not _warned:
                    dump = self._screen_dump()
                    _log(f"[SCREEN]\n{dump}", "debug")
                    # 判斷是 idle（等待輸入）還是真正卡住
                    if "? for shortcuts" in dump:
                        _log("[IDLE-DONE] Claude Code 已完成並等待下一個指令", "info")
                        await self._post("/output", {"text": "✅ Claude Code 完成回覆，等待下一個指令。"})
                    else:
                        _log(f"[WARN] Claude Code 已靜默 {silent_secs:.0f} 秒，可能卡在未偵測到的提示", "warning")
                        await self._post("/output", {
                            "text": f"⚠️ Claude Code 已靜默 {silent_secs:.0f} 秒。目前畫面：\n```\n{dump[:1200]}\n```"
                        })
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
            _log(f"POST {path} 失敗：{e}", "error")
            return None
