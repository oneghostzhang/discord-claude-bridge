import httpx
import discord
from discord.ext import commands
from logger import get_logger

_log = get_logger("claude_code")


class ClaudeCodeBot(commands.Bot):
    """
    接收用戶指令並轉發給 Claude Code，也負責在 Discord 頻道顯示輸出。
    觸發方式：@mention 或私訊
    """

    def __init__(self, target_user_id: int, api_host: str, api_port: int):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.target_user_id = target_user_id
        self.api_base = f"http://{api_host}:{api_port}"
        self._reply_channel: discord.TextChannel | None = None
        self._target_user: discord.User | None = None

    async def on_ready(self):
        self._target_user = await self.fetch_user(self.target_user_id)
        _log.info(f"ClaudeCode Bot 上線：{self.user}")

    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        if message.author.id != self.target_user_id:
            return

        if isinstance(message.channel, discord.TextChannel):
            if self.user not in message.mentions:
                return
            self._reply_channel = message.channel
            content = message.content.replace(f"<@{self.user.id}>", "").strip()
        elif isinstance(message.channel, discord.DMChannel):
            content = message.content
        else:
            return

        if not content:
            return

        _log.info(f"收到指令 → {content[:80]}")
        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{self.api_base}/input",
                    json={"text": content},
                    timeout=10.0,
                )
        except Exception as e:
            _log.error(f"/input 失敗：{e}")

    async def send_output(self, text: str):
        """由 FastAPI /output 端點呼叫，將 Claude Code 輸出發到頻道"""
        target = self._reply_channel or self._target_user
        if not target:
            return
        try:
            while text:
                chunk = text[:1900]
                nl = chunk.rfind("\n")
                if nl > 900:
                    chunk = text[:nl]
                if chunk.strip():
                    await target.send(chunk)
                text = text[len(chunk):].lstrip("\n")
        except Exception as e:
            _log.error(f"發送失敗：{e}")
