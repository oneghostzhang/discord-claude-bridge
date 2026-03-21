from fastapi import FastAPI, HTTPException

from .models import InputPayload, OutputPayload, PromptPayload, ReplyPayload, StatusResponse
from .state import AppState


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
        state.set_reply(payload.text)
        return {"ok": True}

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

    return app
