import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bots.claude_code import ClaudeCodeBot
    from bots.bridge import ClaudeBridgeBot
    from pty_worker.manager import ClaudePtyManager


@dataclass
class AppState:
    pty: "ClaudePtyManager"
    code_bot: "ClaudeCodeBot"
    bridge_bot: "ClaudeBridgeBot"
    get_screen: "callable | None" = None  # 由 OutputRouter 注入

    status: str = "IDLE"          # IDLE | WAITING
    auto_approve: bool = False    # True = 全部允許模式
    shutdown_event: asyncio.Event = field(default_factory=asyncio.Event)
    _reply_event: asyncio.Event = field(default_factory=asyncio.Event)
    _reply_value: str = ""

    def set_reply(self, text: str):
        self._reply_value = text
        self._reply_event.set()

    async def wait_for_reply(self, timeout: float = 300.0) -> str | None:
        self._reply_event.clear()
        try:
            await asyncio.wait_for(self._reply_event.wait(), timeout=timeout)
            return self._reply_value
        except asyncio.TimeoutError:
            return None
