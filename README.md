# Discord Claude Code Bridge

透過 Discord 從手機遠端授權 Claude Code 操作，無需守在電腦前。

---

## 架構總覽

```
[claude --channels]
        ↓ PTY
  pty_worker/router.py     ← 判斷輸出類型（一般輸出 / 確認提示）
        ↓             ↓
  POST /output    POST /prompt
        ↓             ↓
  FastAPI Server (localhost:8765)
        ↓             ↓
ClaudeCode Bot   Bridge Bot
        ↓             ↓
  Discord 頻道   手機 DM + 按鈕
  （顯示輸出）   （授權 / 取消）
                      ↓
               POST /reply
                      ↓
             寫回 PTY → claude
```

### 元件說明

| 元件 | 檔案 | 職責 |
|------|------|------|
| PTY Manager | `pty_worker/manager.py` | 啟動 / 重啟 claude 進程，管理輸入輸出 |
| Screen Renderer | `pty_worker/renderer.py` | pyte 解析終端機控制字元，還原純文字 |
| Output Router | `pty_worker/router.py` | 狀態機判斷輸出類型，呼叫 FastAPI |
| FastAPI Server | `api/server.py` | 協調 PTY ↔ Discord 的所有邏輯 |
| ClaudeCode Bot | `bots/claude_code.py` | 接收你的指令寫入 PTY，轉發輸出到頻道 |
| Bridge Bot | `bots/bridge.py` | 確認提示以按鈕 DM 通知，回傳授權結果 |

### 狀態機

```
IDLE ──→ ACCUMULATING ──→ WAITING ──→ IDLE
         （收集提示行）    （等待授權）
```

---

## 安裝

### 前置需求

- Python 3.11+
- Node.js（用於安裝 Claude Code）
- Claude Code CLI（需先登入）

```bash
npm install -g @anthropic-ai/claude-code
claude          # 首次執行，完成 OAuth 登入後 Ctrl-C 離開
```

### Python 套件

```bash
pip install -r requirements.txt
```

---

## 建立 Discord Bot

前往 [Discord Developer Portal](https://discord.com/developers/applications)，建立**兩個** Bot。

### Bot 1 — ClaudeCode Bot（`DISCORD_TOKEN`）

指令傳入 / 輸出顯示用。

1. New Application → 輸入名稱（例如 `ClaudeCode`）→ Create
2. 左側 **Bot** → Reset Token → Copy（儲存為 `DISCORD_TOKEN`）
3. 開啟 **Message Content Intent**
4. OAuth2 → URL Generator：Scopes 勾選 `bot` + `applications.commands`
5. Bot Permissions 勾選：`Read Messages`、`Send Messages`、`Read Message History`
6. 複製 URL 邀請到你的伺服器

### Bot 2 — Bridge Bot（`BRIDGE_TOKEN`）

確認提示 / 授權按鈕用。

1. New Application → 輸入名稱（例如 `ClaudeBridge`）→ Create
2. 左側 **Bot** → Reset Token → Copy（儲存為 `BRIDGE_TOKEN`）
3. 開啟 **Message Content Intent**
4. OAuth2 → URL Generator：Scopes 勾選 `bot`
5. Bot Permissions 勾選：`Read Messages`、`Send Messages`、`Read Message History`
6. 複製 URL 邀請到你的伺服器

---

## 取得你的 Discord 用戶 ID

1. Discord 設定 → 進階 → 開啟**開發者模式**
2. 右鍵點擊自己的名稱 → **複製用戶 ID**

---

## 設定環境變數

複製範本：

```bash
copy .env.example .env
```

填入 `.env`：

```env
DISCORD_TOKEN=      # ClaudeCode Bot token
BRIDGE_TOKEN=       # Bridge Bot token
TARGET_USER_ID=     # 你的 Discord 用戶 ID

CLAUDE_CMD=claude --channels     # Claude Code 啟動指令
API_HOST=127.0.0.1
API_PORT=8765

# 選填：LM Studio（用於分析確認提示）
LM_STUDIO_URL=http://localhost:1234/v1
LM_STUDIO_MODEL=taide-lx-7b-chat
```

---

## 啟動

```bash
python main.py
```

成功啟動輸出：

```
✅ ClaudeCode Bot 上線：ClaudeCode#xxxx
✅ Bridge Bot 上線：ClaudeBridge#xxxx
🟢 Claude Code Bridge 已啟動，Claude Code 正在運行中。
```

---

## 使用方式

### 傳送指令給 Claude Code

在 Discord 頻道 @mention ClaudeCode Bot：

```
@ClaudeCode 幫我在這個資料夾建立一個 README
```

或透過私訊 ClaudeCode Bot 直接傳送。

### 授權確認提示

當 Claude Code 需要確認時，Bridge Bot 會發送 DM：

```
⚠️ Claude 需要確認
┌─────────────────────────────────┐
│ Would you like to trust this    │
│ folder?                         │
│   1. Yes, trust this folder     │
│   2. No, don't trust            │
└─────────────────────────────────┘
[ 1. Yes, trust this folder ]  [ 2. No, don't trust ]  [ ✕ 取消 ]
```

點擊按鈕即可授權，無需打字。也可以在頻道 @mention Bridge Bot 回覆數字或 `yes`/`no`。

逾時 5 分鐘未回覆，自動送出 Ctrl-C 取消。

### API（除錯用）

FastAPI 自動產生文件，可在瀏覽器開啟：

```
http://localhost:8765/docs
```

| 端點 | 說明 |
|------|------|
| `GET /status` | 查詢目前狀態（IDLE / WAITING） |
| `POST /output` | PTY → Discord 輸出（內部使用） |
| `POST /prompt` | PTY → Discord 確認提示（內部使用） |
| `POST /reply` | Discord → PTY 授權回覆（內部使用） |
| `POST /input` | Discord → PTY 指令輸入（內部使用） |
| `POST /restart` | 重啟 claude 進程 |

---

## 選填：LM Studio

啟用後，Bridge Bot 收到確認提示時會額外補上一句繁體中文說明。

1. 安裝 [LM Studio](https://lmstudio.ai/) 並下載模型
2. Local Server → Start Server（預設 port 1234）
3. `.env` 填入 `LM_STUDIO_URL` 和 `LM_STUDIO_MODEL`

未設定時程式正常運作，只是少了中文說明。

---

## 已知問題

**Discord 出現大量 `? for shortcuts` 垃圾訊息**
pyte 渲染器會抓到 Claude Code UI 底部的 hint 文字（如 `? for shortcuts`、`medium · /effort`），
並當作一般輸出傳到頻道。目前尚未過濾，待修。
暫時處理：忽略這些訊息，不影響實際功能。

**`--channels` 格式**
`CLAUDE_CMD` 必須使用完整 tag 格式，否則報錯：
```env
# 正確
CLAUDE_CMD=claude --channels plugin:discord@claude-plugins-official

# 錯誤（缺少 tag 前綴）
CLAUDE_CMD=claude --channels discord
```

---

## 常見問題

**`PrivilegedIntentsRequired` 錯誤**
Developer Portal → 對應 Bot → Bot 頁面 → 開啟 Message Content Intent → Save Changes

**PowerShell 拒絕執行 `claude`**
```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

**Slash Commands 沒出現**
等待約 1 小時讓 Discord 同步，或重新邀請 Bot。

**支援 Mac / Linux 嗎**
目前不支援，`winpty` 套件僅限 Windows。

---

## 檔案結構

```
discord_claude_bot/
├── main.py                     # 統一啟動入口
├── api/
│   ├── models.py               # Pydantic 資料結構
│   ├── state.py                # 全域狀態
│   └── server.py               # FastAPI 端點
├── pty_worker/
│   ├── manager.py              # PTY 進程管理
│   ├── renderer.py             # pyte 終端機渲染
│   └── router.py               # 輸出路由狀態機
├── bots/
│   ├── claude_code.py          # ClaudeCode Bot
│   └── bridge.py               # Bridge Bot（授權按鈕）
├── requirements.txt
├── .env                        # 環境變數（不進 git）
└── .env.example                # 環境變數範本
```
