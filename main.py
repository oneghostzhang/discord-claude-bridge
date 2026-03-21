"""
Claude Code Bridge — 統一啟動入口
啟動 FastAPI server、PTY worker、ClaudeCode Bot、Bridge Bot
全部跑在同一個 asyncio event loop
"""

import asyncio
import os

import uvicorn
from dotenv import load_dotenv

load_dotenv()

from logger import get_logger, setup_logging
setup_logging()

from api.server import create_app
from api.state import AppState
from bots.bridge import ClaudeBridgeBot
from bots.claude_code import ClaudeCodeBot
from pty_worker.manager import ClaudePtyManager
from pty_worker.router import OutputRouter

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
BRIDGE_TOKEN = os.environ["BRIDGE_TOKEN"]
TARGET_USER_ID = int(os.environ["TARGET_USER_ID"])
API_HOST = os.environ.get("API_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("API_PORT", "8765"))


_log = get_logger("main")


async def main():
    _log.info("Claude Code Bridge 啟動中…")
    pty_manager = ClaudePtyManager()
    code_bot = ClaudeCodeBot(TARGET_USER_ID, API_HOST, API_PORT)
    bridge_bot = ClaudeBridgeBot(TARGET_USER_ID, API_HOST, API_PORT)

    state = AppState(pty_manager, code_bot, bridge_bot)
    app = create_app(state)

    config = uvicorn.Config(app, host=API_HOST, port=API_PORT, log_level="warning")
    server = uvicorn.Server(config)

    await pty_manager.start()

    router = OutputRouter(pty_manager, API_HOST, API_PORT)
    state.get_screen = router._screen_dump

    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(server.serve())
            tg.create_task(router.run())
            tg.create_task(code_bot.start(DISCORD_TOKEN))
            tg.create_task(bridge_bot.start(BRIDGE_TOKEN))
    except* KeyboardInterrupt:
        pass
    except* Exception as eg:
        for exc in eg.exceptions:
            _log.error(f"錯誤：{exc}")


if __name__ == "__main__":
    asyncio.run(main())
