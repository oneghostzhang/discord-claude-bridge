"""
Discord Bot with Claude AI
- 多輪對話記憶 (每個頻道/用戶獨立記憶)
- 程式碼協助 (語法高亮輸出)
- Slash Commands: /ask, /code, /clear, /history
"""

import os
import json
import asyncio
import urllib.request
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from collections import defaultdict

load_dotenv()

# ── 設定 ──────────────────────────────────────────────
DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
LM_STUDIO_URL = os.environ.get("LM_STUDIO_URL", "http://localhost:1234/v1")
LM_STUDIO_MODEL = os.environ.get("LM_STUDIO_MODEL", "taide-lx-7b-chat")
MAX_HISTORY = 20          # 每個對話最多保留幾則訊息
MAX_RESPONSE_LENGTH = 1900  # Discord 限制 2000 字元

SYSTEM_PROMPT = """你是一個友善且專業的 AI 助理，部署在 Discord 上。
- 使用繁體中文回答（除非用戶用其他語言）
- 程式碼請用 Markdown 程式碼區塊包裝，並標示語言
- 回答盡量簡潔，必要時再詳細說明
- 對於程式碼問題，提供可直接執行的範例"""

# ── 初始化 ────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)

# 對話歷史：key = (guild_id, user_id) 或 (None, user_id) for DM
conversation_history: dict[tuple, list] = defaultdict(list)


def get_history_key(interaction: discord.Interaction) -> tuple:
    guild_id = interaction.guild_id if interaction.guild else None
    return (guild_id, interaction.user.id)


def add_to_history(key: tuple, role: str, content: str):
    history = conversation_history[key]
    history.append({"role": role, "content": content})
    # 保持最近 MAX_HISTORY 則（保留偶數以維持 user/assistant 交替）
    if len(history) > MAX_HISTORY:
        conversation_history[key] = history[-MAX_HISTORY:]


def split_response(text: str, max_len: int = MAX_RESPONSE_LENGTH) -> list[str]:
    """將長回應切分成多則訊息，避免超過 Discord 限制"""
    if len(text) <= max_len:
        return [text]

    parts = []
    while text:
        # 盡量在換行處切斷
        cut = text[:max_len]
        last_newline = cut.rfind("\n")
        if last_newline > max_len // 2:
            cut = text[:last_newline]
        parts.append(cut)
        text = text[len(cut):].lstrip("\n")
    return parts


async def ask_claude(history: list[dict], user_message: str) -> str:
    """呼叫 LM Studio API，回傳回應文字"""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history + [{"role": "user", "content": user_message}]

    payload = json.dumps({
        "model": LM_STUDIO_MODEL,
        "messages": messages,
        "max_tokens": 4096,
        "temperature": 0.7,
    }).encode()

    req = urllib.request.Request(
        f"{LM_STUDIO_URL}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    loop = asyncio.get_running_loop()
    def _call():
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"].strip()
    return await loop.run_in_executor(None, _call)


# ── Slash Commands ────────────────────────────────────

@bot.tree.command(name="ask", description="詢問 Claude（保留對話記憶）")
@app_commands.describe(question="你想問什麼？")
async def ask(interaction: discord.Interaction, question: str):
    await interaction.response.defer(thinking=True)

    key = get_history_key(interaction)
    print(f"[/ask] {interaction.user} → {question}")

    try:
        answer = await ask_claude(conversation_history[key], question)

        # 儲存對話歷史
        add_to_history(key, "user", question)
        add_to_history(key, "assistant", answer)

        # 分段發送（處理長回應）
        parts = split_response(answer)
        await interaction.followup.send(parts[0])
        for part in parts[1:]:
            await interaction.channel.send(part)

        print(f"[/ask] 回覆完成（{len(answer)} 字）")

    except Exception as e:
        print(f"[/ask] 錯誤：{e}")
        await interaction.followup.send(f"❌ 發生錯誤：{e}")


@bot.tree.command(name="code", description="請 Claude 協助程式碼（分析、生成、除錯）")
@app_commands.describe(
    language="程式語言（例如 python、javascript）",
    task="你要做什麼？（例如：寫一個排序函式、解釋這段 bug）",
    code="貼上你的程式碼（選填）"
)
async def code_cmd(
    interaction: discord.Interaction,
    language: str,
    task: str,
    code: str = ""
):
    await interaction.response.defer(thinking=True)

    key = get_history_key(interaction)

    # 組合 prompt
    prompt = f"語言：{language}\n任務：{task}"
    if code:
        prompt += f"\n\n程式碼：\n```{language}\n{code}\n```"

    print(f"[/code] {interaction.user} → {language} / {task}")

    try:
        answer = await ask_claude(conversation_history[key], prompt)
        add_to_history(key, "user", prompt)
        add_to_history(key, "assistant", answer)

        parts = split_response(answer)
        await interaction.followup.send(parts[0])
        for part in parts[1:]:
            await interaction.channel.send(part)

        print(f"[/code] 回覆完成（{len(answer)} 字）")

    except Exception as e:
        print(f"[/code] 錯誤：{e}")
        await interaction.followup.send(f"❌ 發生錯誤：{e}")


@bot.tree.command(name="clear", description="清除與 Claude 的對話記憶")
async def clear(interaction: discord.Interaction):
    key = get_history_key(interaction)
    count = len(conversation_history[key])
    conversation_history[key].clear()
    await interaction.response.send_message(
        f"✅ 已清除 {count} 則對話記憶。", ephemeral=True
    )


@bot.tree.command(name="history", description="查看目前對話記憶筆數")
async def history_cmd(interaction: discord.Interaction):
    key = get_history_key(interaction)
    count = len(conversation_history[key])
    await interaction.response.send_message(
        f"📝 目前記憶中有 **{count}** 則對話（上限 {MAX_HISTORY} 則）。",
        ephemeral=True
    )


# ── 一般訊息回應（@mention） ──────────────────────────

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # 只在被 @mention 時回應
    if bot.user not in message.mentions:
        await bot.process_commands(message)
        return

    # 移除 mention 取得純文字
    content = message.content.replace(f"<@{bot.user.id}>", "").strip()
    if not content:
        await message.reply("你好！請說說你需要什麼幫助？")
        return

    guild_id = message.guild.id if message.guild else None
    key = (guild_id, message.author.id)

    print(f"[@mention] {message.author} → {content}")

    async with message.channel.typing():
        try:
            answer = await ask_claude(conversation_history[key], content)
            add_to_history(key, "user", content)
            add_to_history(key, "assistant", answer)

            parts = split_response(answer)
            await message.reply(parts[0])
            for part in parts[1:]:
                await message.channel.send(part)

            print(f"[@mention] 回覆完成（{len(answer)} 字）")
        except Exception as e:
            print(f"[@mention] 錯誤：{e}")
            await message.reply(f"❌ 發生錯誤：{e}")

    await bot.process_commands(message)


# ── Bot 啟動 ──────────────────────────────────────────

@bot.event
async def on_ready():
    await bot.tree.sync()  # 同步 Slash Commands
    print(f"✅ Bot 已上線：{bot.user} (ID: {bot.user.id})")
    print(f"   已載入 {len(bot.tree.get_commands())} 個 Slash Commands")


bot.run(DISCORD_TOKEN)
