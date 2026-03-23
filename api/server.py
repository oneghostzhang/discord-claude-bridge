import re

from fastapi import FastAPI, HTTPException

from .models import AutoApprovePayload, InputPayload, OutputPayload, PromptPayload, ReplyPayload, StatusResponse
from .state import AppState
from logger import get_logger

_log = get_logger("server")

# ── 唯讀操作偵測 ───────────────────────────────────────────────
_READONLY_BASH = re.compile(
    r"Bash\(\s*(grep|find|ls|head|cat|tail|wc|du|df|pwd|diff|file|stat|which|echo|sort|uniq|strings)\b",
    re.IGNORECASE,
)
_RISKY_BASH = re.compile(
    r"Bash\([^)]*\b(rm\b|del\b|rmdir|mv\b|move\b|chmod|chown|kill\b|sudo\b"
    r"|pip\b|npm\b|yarn\b|node\b|python\b|ruby\b|perl\b|curl\b|wget\b"
    r"|git\b|bash\b|(?<!\w)sh\b|powershell|cmd\b|truncate|dd\b|mkfs)\b",
    re.IGNORECASE,
)
_WRITE_OP = re.compile(r"^(Write|Edit|MultiEdit)\(", re.MULTILINE)


_FETCH_OP = re.compile(r"^(Fetch|WebFetch|WebSearch)\b|fetch content from", re.IGNORECASE | re.MULTILINE)


def _is_readonly_prompt(text: str) -> bool:
    """判斷授權提示是否為純讀取 / 唯讀 / 網路請求操作，可安全自動批准。"""
    if _WRITE_OP.search(text):
        return False
    if _RISKY_BASH.search(text):
        return False
    has_read = bool(re.search(r"^Read\(|^Read file", text, re.MULTILINE))
    has_safe_bash = bool(_READONLY_BASH.search(text))
    has_fetch = bool(_FETCH_OP.search(text))
    return has_read or has_safe_bash or has_fetch


def create_app(state: AppState) -> FastAPI:
    app = FastAPI(
        title="Claude Code Bridge API",
        description="協調 PTY Worker 與 Discord Bot 的內部 API",
        version="2.0.0",
    )

    @app.post("/output", summary="PTY 一般輸出 → ClaudeCode Bot")
    async def post_output(payload: OutputPayload):
        await state.code_bot.send_output(payload.text)
        return {"ok": True}

    @app.post("/prompt", summary="PTY 確認提示 → Bridge Bot（長輪詢，等待授權）")
    async def post_prompt(payload: PromptPayload):
        state.status = "WAITING"

        # 全部允許模式（用戶手動開啟）
        if state.auto_approve:
            _log.info("[AUTO-ALL] 全部允許模式，自動批准")
            state.status = "IDLE"
            return {"reply": "1", "timeout": False}

        # 唯讀操作自動批准
        if _is_readonly_prompt(payload.text):
            _log.info("[AUTO-RO] 偵測到唯讀操作，自動批准")
            state.status = "IDLE"
            return {"reply": "1", "timeout": False}

        await state.bridge_bot.send_prompt(payload.text)
        reply = await state.wait_for_reply(timeout=300.0)
        state.status = "IDLE"

        if reply is None:
            state.pty.sendintr()
            await state.bridge_bot.notify("⏰ 等待逾時（5 分鐘），已送出 Ctrl-C。")
            return {"reply": None, "timeout": True}

        return {"reply": reply, "timeout": False}

    @app.post("/reply", summary="Bridge Bot 收到用戶授權後通知 API")
    async def post_reply(payload: ReplyPayload):
        if state.status != "WAITING":
            raise HTTPException(status_code=400, detail="目前沒有等待授權的提示")

        if payload.text == "__auto_all__":
            state.auto_approve = True
            _log.info("[AUTO-ALL] 用戶開啟全部允許模式")
            await state.bridge_bot.notify(
                "⚡ 已開啟**全部允許**模式，後續所有操作自動授權。\n"
                "發送 `/auto off` 可停止。"
            )
            state.set_reply("1")
        else:
            state.set_reply(payload.text)

        return {"ok": True}

    @app.post("/auto_approve", summary="切換全部允許模式")
    async def post_auto_approve(payload: AutoApprovePayload):
        state.auto_approve = payload.enabled
        status = "開啟" if payload.enabled else "關閉"
        _log.info(f"[AUTO-ALL] 全部允許模式已{status}")
        return {"ok": True, "auto_approve": state.auto_approve}

    @app.post("/input", summary="ClaudeCode Bot 收到用戶指令後寫入 PTY")
    async def post_input(payload: InputPayload):
        state.pty.write(payload.text)
        return {"ok": True}

    @app.get("/screen", summary="取得目前 pyte 畫面（診斷用）")
    async def get_screen():
        dump = state.get_screen() if state.get_screen else "(未初始化)"
        return {"screen": dump}

    @app.post("/restart", summary="重啟 claude 進程")
    async def post_restart():
        await state.pty.restart()
        await state.bridge_bot.notify("🔄 Claude Code 已重啟。")
        return {"ok": True}

    @app.get("/status", response_model=StatusResponse, summary="查詢目前狀態")
    async def get_status():
        return StatusResponse(
            status=state.status,
            claude_alive=state.pty.is_alive(),
        )

    @app.post("/shutdown", summary="正常關閉整個系統")
    async def post_shutdown():
        state.shutdown_event.set()
        return {"ok": True}

    return app
