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

    tasks = [
        asyncio.create_task(server.serve(),              name="server"),
        asyncio.create_task(router.run(),                name="router"),
        asyncio.create_task(code_bot.start(DISCORD_TOKEN),  name="code_bot"),
        asyncio.create_task(bridge_bot.start(BRIDGE_TOKEN), name="bridge_bot"),
    ]

    # 等待：shutdown 訊號 或 任意一個任務失敗
    shutdown_task = asyncio.create_task(state.shutdown_event.wait(), name="shutdown")
    try:
        done, _ = await asyncio.wait(
            tasks + [shutdown_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        # 若是某個核心任務意外結束（非 shutdown），記錄原因
        for t in done:
            if t is not shutdown_task and not t.cancelled():
                exc = t.exception()
                if exc:
                    _log.error(f"任務 {t.get_name()} 意外結束：{exc}")
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        _log.info("關閉中，清理資源…")
        # 1. 通知 Claude PTY 結束
        pty_manager.sendintr()
        await asyncio.sleep(0.5)
        # 2. 停止 uvicorn
        server.should_exit = True
        # 3. 關閉 Discord bots
        await asyncio.gather(code_bot.close(), bridge_bot.close(), return_exceptions=True)
        # 4. 取消所有剩餘任務
        for t in tasks + [shutdown_task]:
            t.cancel()
        await asyncio.gather(*tasks, shutdown_task, return_exceptions=True)
        _log.info("已關閉。")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
