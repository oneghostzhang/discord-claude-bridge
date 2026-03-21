import asyncio
import re

import httpx

from .manager import ClaudePtyManager
from .renderer import ScreenRenderer

# 偵測確認提示的正規表示式
PROMPT_PATTERNS = [
    re.compile(r"do you want|would you like|are you sure", re.IGNORECASE),
    re.compile(r"proceed\?|continue\?|confirm\?", re.IGNORECASE),
    re.compile(r"\(y(?:es)?[/|]n(?:o)?\)", re.IGNORECASE),
    re.compile(r"enter to (select|confirm)", re.IGNORECASE),
    re.compile(r"this command requires approval", re.IGNORECASE),
    re.compile(r"quick safety check", re.IGNORECASE),
    re.compile(r"is this a project you created", re.IGNORECASE),
    re.compile(r"trust this folder", re.IGNORECASE),
    re.compile(r"esc to cancel", re.IGNORECASE),
]

OPTION_LINE = re.compile(r"^\s*[>\*]?\s*\d+[\.\)]\s+\S")
PROMPT_END = re.compile(
    r"esc to cancel|enter to confirm|enter to select|tab to amend",
    re.IGNORECASE,
)

# Claude Code UI 的固定裝飾文字，直接忽略，不當作輸出或提示
NOISE_LINES = re.compile(
    r"^\s*("
    r"\? for shortcuts"
    r"|ctrl\+g to edit"
    r"|medium\s*[·•]\s*/effort"
    r"|low\s*[·•]\s*/effort"
    r"|high\s*[·•]\s*/effort"
    r"|max\s*[·•]\s*/effort"
    r"|[─═]{10,}"           # 分隔線
    r"|>\s*$"               # 空的輸入提示符
    r")\s*$",
    re.IGNORECASE,
)

RESTART_DELAY = 5  # 進程結束後幾秒自動重啟


def _is_prompt_line(text: str) -> bool:
    return any(p.search(text) for p in PROMPT_PATTERNS)


class OutputRouter:
    """
    讀取 PTY 輸出，透過狀態機判斷是一般輸出還是確認提示，
    再呼叫對應的 FastAPI 端點。

    狀態：IDLE → ACCUMULATING → WAITING → IDLE
    """

    def __init__(self, pty: ClaudePtyManager, api_host: str, api_port: int):
        self.pty = pty
        self.api_base = f"http://{api_host}:{api_port}"
        self.renderer = ScreenRenderer()

        self._output_buffer = ""
        self._last_chunk_time = 0.0
        self._prompt_lines: list[str] = []
        self._state = "IDLE"

    async def run(self):
        asyncio.create_task(self._flush_loop())

        while True:
            chunk = await self.pty.output_queue.get()

            if chunk is None:
                await self._post("/output", {"text": "⚠️ Claude process 已結束，{} 秒後自動重啟…".format(RESTART_DELAY)})
                await asyncio.sleep(RESTART_DELAY)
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

        # Claude Code UI 裝飾文字，直接丟棄
        if NOISE_LINES.match(stripped):
            return

        # 等待授權中，忽略所有新輸出
        if self._state == "WAITING":
            return

        is_end = bool(PROMPT_END.search(stripped))
        is_prompt = _is_prompt_line(stripped) or bool(OPTION_LINE.match(stripped))

        if self._state == "ACCUMULATING":
            self._prompt_lines.append(stripped)
            if is_end:
                await self._dispatch_prompt()
            return

        if is_prompt or is_end:
            await self._flush_output()
            self._state = "ACCUMULATING"
            self._prompt_lines = [stripped]
            if is_end:
                await self._dispatch_prompt()
        else:
            self._output_buffer += stripped + "\n"
            self._last_chunk_time = asyncio.get_event_loop().time()

    async def _dispatch_prompt(self):
        if not self._prompt_lines:
            self._state = "IDLE"
            return

        prompt_text = "\n".join(self._prompt_lines)
        self._prompt_lines = []
        self._state = "WAITING"

        resp = await self._post("/prompt", {"text": prompt_text}, timeout=310.0)

        if resp:
            data = resp.json()
            if not data.get("timeout"):
                reply = (data.get("reply") or "").strip()
                if reply and reply != "__cancel__":
                    self.pty.write(reply)
                else:
                    self.pty.sendintr()

        self._state = "IDLE"
        self.renderer.reset_tracking()

    async def _flush_output(self):
        if not self._output_buffer.strip():
            self._output_buffer = ""
            return
        text = self._output_buffer
        self._output_buffer = ""
        await self._post("/output", {"text": f"```\n{text[:1800]}\n```"})

    async def _flush_loop(self):
        """定期將緩衝區輸出刷新到 Discord（避免小量輸出被卡住）"""
        while True:
            await asyncio.sleep(1.2)
            if self._state == "WAITING":
                continue
            now = asyncio.get_event_loop().time()
            if self._output_buffer.strip() and (now - self._last_chunk_time) >= 0.8:
                await self._flush_output()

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
            print(f"[Router] POST {path} 失敗：{e}")
            return None
