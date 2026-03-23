import re

import httpx
import discord
from discord import ui
from discord.ext import commands
from dotenv import load_dotenv
import os

load_dotenv()

from logger import get_logger
_log = get_logger("bridge")

OPTION_RE = re.compile(r"^\s*[>\*]?\s*(\d+)[.\)]\s+(.+)$", re.MULTILINE)

# ── 授權提示解析 ───────────────────────────────────────────────

_RISKY_IN_BASH = re.compile(
    r"\b(rm\b|del\b|rmdir|chmod|chown|sudo|pip\b|npm\b|yarn\b|curl\b|wget\b"
    r"|python\b|ruby\b|perl\b|node\b|bash\b|(?<!\w)sh\b)\b",
    re.IGNORECASE,
)
_NOISE_LINE = re.compile(
    r"esc to cancel|tab to amend|ctrl\+[a-z]|do you want",
    re.IGNORECASE,
)
_GENERIC_HEADER = re.compile(
    r"^(Read file|Write file|Bash command|List .+|project)$",
    re.IGNORECASE,
)


def _parse_prompt(text: str):
    """
    解析授權提示，回傳 (icon, title, color, description)。
    description 為乾淨的操作說明，去除雜訊與選項行。
    """
    lines = [l.strip() for l in text.split("\n") if l.strip()]

    # 過濾：雜訊行、選項行
    content = [
        l for l in lines
        if not _NOISE_LINE.search(l)
        and not OPTION_RE.match(l)
        and not re.match(r"^[>*]\s*\d+[\.\)]", l)
    ]

    # 非上下文行（不以 ⎿ 開頭）= 本次實際請求的操作
    pending = [l for l in content if not l.startswith("⎿")]

    has_write = any(re.search(r"^(Write|Edit|MultiEdit)\(", l) for l in pending)
    has_read  = any(re.search(r"^Read\(|^Read file", l) for l in pending)
    has_bash  = any(l.startswith("Bash(") for l in pending)
    has_fetch = any(re.search(r"^(Fetch|WebFetch|WebSearch)\b|fetch content from", l, re.IGNORECASE) for l in pending + content)
    # 只搜尋 Bash( 括號內的指令內容，避免誤判 "Bash" 前綴本身
    has_risky = any(_RISKY_IN_BASH.search(l[5:]) for l in pending if l.startswith("Bash("))

    if has_write:
        icon, title, color = "✏️", "寫入 / 編輯檔案", discord.Color.red()
    elif has_risky:
        icon, title, color = "⚠️", "執行敏感指令", discord.Color.red()
    elif has_fetch:
        icon, title, color = "🌐", "網路請求", discord.Color.blue()
    elif has_bash and has_read:
        icon, title, color = "🔧", "讀取 + 執行指令", discord.Color.orange()
    elif has_bash:
        icon, title, color = "⚡", "執行指令", discord.Color.orange()
    elif has_read:
        icon, title, color = "📖", "讀取檔案", discord.Color.blue()
    else:
        icon, title, color = "🔧", "操作確認", discord.Color.orange()

    # 組合說明：只保留 pending 行，濾掉通用標頭
    desc_lines = [l for l in pending if not _GENERIC_HEADER.match(l)]
    desc = "\n".join(desc_lines[:8])

    return icon, title, color, desc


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
            _log.error(f"/reply 失敗：{e}")


class FullAutoButton(ui.Button):
    """一鍵開啟「全部允許」模式，後續所有提示自動批准。"""

    def __init__(self, api_base: str):
        super().__init__(
            label="⚡ 全部允許",
            style=discord.ButtonStyle.success,
            custom_id="opt_auto_all",
        )
        self.api_base = api_base

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=None)
        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{self.api_base}/reply",
                    json={"text": "__auto_all__"},
                    timeout=10.0,
                )
        except Exception as e:
            _log.error(f"/reply (auto_all) 失敗：{e}")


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
            _log.error(f"/reply (cancel) 失敗：{e}")


class PromptView(ui.View):
    """確認提示的互動按鈕：最多 3 個選項 + 全部允許 + 取消（共 5 個）"""

    def __init__(self, options: list[tuple[str, str]], api_base: str):
        super().__init__(timeout=300)
        for num, label in options[:3]:
            self.add_item(OptionButton(num, label, api_base))
        self.add_item(FullAutoButton(api_base))
        self.add_item(CancelButton(api_base))


# ── Bridge Bot ────────────────────────────────────────────────

class ClaudeBridgeBot(commands.Bot):
    """
    接收 Claude Code 確認提示，以 Discord Embed + 按鈕發送 DM，
    用戶點擊後將結果回傳給 FastAPI。
    支援文字指令：/auto off（關閉全部允許模式）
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
        _log.info(f"Bridge Bot 上線：{self.user}")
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

        # 指令：說明
        if content.strip().lower() == "/help":
            embed = discord.Embed(title="📋 指令說明", color=discord.Color.blurple())
            embed.add_field(name="/help", value="顯示所有可用指令", inline=False)
            embed.add_field(name="/auto off", value="關閉**全部允許**模式，恢復手動授權確認", inline=False)
            embed.add_field(name="/shutdown", value="正常關閉整個 Claude Code Bridge 系統", inline=False)
            embed.add_field(
                name="授權按鈕",
                value=(
                    "**[ 1. Yes ]** — 同意本次操作\n"
                    "**[ 2. Yes, allow... ]** — 同意並允許本 session 同類操作\n"
                    "**[ ⚡ 全部允許 ]** — 後續所有操作自動批准（可用 `/auto off` 停止）\n"
                    "**[ ✕ 取消 ]** — 拒絕並送出 Ctrl-C"
                ),
                inline=False,
            )
            embed.set_footer(text="自動批准：唯讀操作（Read / grep / ls…）與網路請求（Fetch / WebSearch）")
            await message.channel.send(embed=embed)
            return

        # 指令：關閉系統
        if content.strip().lower() == "/shutdown":
            await message.channel.send("🔴 正在關閉 Claude Code Bridge…")
            try:
                async with httpx.AsyncClient() as client:
                    await client.post(f"{self.api_base}/shutdown", timeout=5.0)
            except Exception as e:
                _log.error(f"/shutdown 失敗：{e}")
            return

        # 指令：關閉全部允許模式
        if content.strip().lower() == "/auto off":
            try:
                async with httpx.AsyncClient() as client:
                    await client.post(
                        f"{self.api_base}/auto_approve",
                        json={"enabled": False},
                        timeout=10.0,
                    )
                await message.channel.send("✋ 已關閉**全部允許**模式，恢復手動授權。")
            except Exception as e:
                _log.error(f"/auto_approve off 失敗：{e}")
            return

        _log.info(f"收到文字回覆 → {content[:40]}")
        try:
            async with httpx.AsyncClient() as client:
                await client.post(
                    f"{self.api_base}/reply",
                    json={"text": content},
                    timeout=10.0,
                )
        except Exception as e:
            _log.error(f"/reply 失敗：{e}")

    async def send_prompt(self, text: str):
        """由 FastAPI /prompt 端點呼叫，發送確認提示給用戶"""
        options = OPTION_RE.findall(text)
        icon, title, color, desc = _parse_prompt(text)

        embed = discord.Embed(title=f"{icon} {title}", color=color)

        if desc:
            embed.description = f"```\n{desc[:900]}\n```"

        if options:
            opts_text = "\n".join(f"**{num}.** {label}" for num, label in options)
            embed.add_field(name="選項", value=opts_text, inline=False)

        embed.set_footer(text="唯讀操作會自動批准 · 發送 /auto off 可關閉全部允許")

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
            _log.error(f"send_prompt 失敗：{e}")

    async def notify(self, text: str):
        """發送純文字通知（上線提示、逾時通知等）"""
        target = self._reply_channel or self._target_user
        if not target:
            return
        try:
            await target.send(text)
        except Exception as e:
            _log.error(f"notify 失敗：{e}")
