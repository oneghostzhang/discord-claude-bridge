import asyncio
import json
import re
import urllib.request

import httpx
import discord
from discord import ui
from discord.ext import commands
from dotenv import load_dotenv
import os

load_dotenv()

LM_STUDIO_URL = os.environ.get("LM_STUDIO_URL", "")
LM_STUDIO_MODEL = os.environ.get("LM_STUDIO_MODEL", "taide-lx-7b-chat")

OPTION_RE = re.compile(r"^\s*[>\*]?\s*(\d+)[.\)]\s+(.+)$", re.MULTILINE)


def _analyze_prompt(prompt_text: str) -> str:
    """用 LM Studio 分析確認提示，回傳繁體中文說明（選填功能）"""
    if not LM_STUDIO_URL:
        return ""
    try:
        payload = json.dumps({
            "model": LM_STUDIO_MODEL,
            "messages": [{
                "role": "user",
                "content": (
                    f"以下是 Claude Code 的確認提示，請用一句繁體中文簡短說明它要做什麼，"
                    f"不要加任何前綴或標點符號以外的字：\n\n{prompt_text}"
                ),
            }],
            "max_tokens": 100,
            "temperature": 0.3,
        }).encode()
        req = urllib.request.Request(
            f"{LM_STUDIO_URL}/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        print(f"[analyze_prompt] 失敗：{e}")
        return ""


# ── Discord UI 元件 ───────────────────────────────────────────

class OptionButton(ui.Button):
    def __init__(self, num: str, label: str, api_base: str):
        super().__init__(
            label=f"{num}. {label[:60]}",
            style=discord.ButtonStyle.primary,
            custom_id=f"opt_{num}",
        )
        self.num = num
        self.api_base = api_base

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=None)
        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{self.api_base}/reply",
                    json={"text": self.num},
                    timeout=10.0,
                )
        except Exception as e:
            print(f"[Bridge] /reply 失敗：{e}")


class CancelButton(ui.Button):
    def __init__(self, api_base: str):
        super().__init__(
            label="✕ 取消 (Ctrl-C)",
            style=discord.ButtonStyle.danger,
            custom_id="opt_cancel",
        )
        self.api_base = api_base

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=None)
        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{self.api_base}/reply",
                    json={"text": "__cancel__"},
                    timeout=10.0,
                )
        except Exception as e:
            print(f"[Bridge] /reply 失敗：{e}")


class PromptView(ui.View):
    """確認提示的互動按鈕，每個選項一個按鈕 + 取消按鈕"""

    def __init__(self, options: list[tuple[str, str]], api_base: str):
        super().__init__(timeout=300)
        for num, label in options[:4]:  # Discord 每行最多 5 個，預留取消按鈕
            self.add_item(OptionButton(num, label, api_base))
        self.add_item(CancelButton(api_base))


# ── Bridge Bot ────────────────────────────────────────────────

class ClaudeBridgeBot(commands.Bot):
    """
    接收 Claude Code 確認提示，以 Discord Embed + 按鈕發送 DM，
    用戶點擊後將結果回傳給 FastAPI。
    文字回覆方式（@mention 或私訊）同樣支援。
    """

    def __init__(self, target_user_id: int, api_host: str, api_port: int):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.target_user_id = target_user_id
        self.api_base = f"http://{api_host}:{api_port}"
        self._target_user: discord.User | None = None
        self._reply_channel: discord.TextChannel | None = None

    async def on_ready(self):
        self._target_user = await self.fetch_user(self.target_user_id)
        print(f"✅ Bridge Bot 上線：{self.user}")
        await self.notify("🟢 Claude Code Bridge 已啟動，Claude Code 正在運行中。")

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

        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{self.api_base}/reply",
                    json={"text": content},
                    timeout=10.0,
                )
        except Exception as e:
            print(f"[Bridge] /reply 失敗：{e}")

    async def send_prompt(self, text: str):
        """由 FastAPI /prompt 端點呼叫，發送確認提示給用戶"""
        options = OPTION_RE.findall(text)

        embed = discord.Embed(
            title="⚠️ Claude 需要確認",
            description=f"```\n{text[:1000]}\n```",
            color=discord.Color.orange(),
        )

        view = PromptView(options, self.api_base) if options else None
        target = self._reply_channel or self._target_user
        if not target:
            return

        try:
            if view:
                await target.send(embed=embed, view=view)
            else:
                await target.send(embed=embed, content="回覆 `yes`/`no` 或數字：")
        except Exception as e:
            print(f"[Bridge] send_prompt 失敗：{e}")

        # 異步補發 LM Studio 分析說明（不阻塞按鈕顯示）
        asyncio.create_task(self._send_analysis(text))

    async def _send_analysis(self, prompt_text: str):
        analysis = await asyncio.get_running_loop().run_in_executor(
            None, _analyze_prompt, prompt_text
        )
        if analysis:
            await self.notify(f"📋 {analysis}")

    async def notify(self, text: str):
        """發送純文字通知（上線提示、逾時通知等）"""
        target = self._reply_channel or self._target_user
        if not target:
            return
        try:
            await target.send(text)
        except Exception as e:
            print(f"[Bridge] notify 失敗：{e}")
