import asyncio
import os

import winpty
from dotenv import load_dotenv

load_dotenv()

from logger import get_logger
_log = get_logger("manager")

CLAUDE_CMD = os.environ.get("CLAUDE_CMD", "claude --channels")


class ClaudePtyManager:
    """管理 claude 進程的 PTY，負責啟動、重啟、讀寫"""

    def __init__(self):
        self.pty: winpty.PtyProcess | None = None
        self.output_queue: asyncio.Queue = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._spawn()

    def _spawn(self):
        self.pty = winpty.PtyProcess.spawn(CLAUDE_CMD)
        self._loop.run_in_executor(None, self._read_thread)
        _log.info(f"PTY 已啟動：{CLAUDE_CMD}")

    def _read_thread(self):
        while True:
            try:
                data = self.pty.read(4096)
                if data:
                    self._loop.call_soon_threadsafe(
                        self.output_queue.put_nowait, data
                    )
            except EOFError:
                self._loop.call_soon_threadsafe(
                    self.output_queue.put_nowait, None
                )
                break
            except Exception:
                break

    def write(self, text: str):
        if self.pty and self.pty.isalive():
            self.pty.write(text + "\r")  # Ink TUI 在 Windows PTY 下只認 \r

    def sendintr(self):
        """送出 Ctrl-C"""
        if self.pty:
            self.pty.write("\x03")

    async def restart(self):
        if self.pty and self.pty.isalive():
            self.sendintr()
            await asyncio.sleep(1)
        self._spawn()

    def is_alive(self) -> bool:
        return self.pty is not None and self.pty.isalive()
