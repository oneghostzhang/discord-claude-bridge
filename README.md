# Discord Claude Code Bridge

透過 Discord 從手機遠端控制 Claude Code，無需守在電腦前。

> **目前僅支援 Windows**（依賴 `winpty`）

---

## 功能特色

- 📱 手機透過 Discord 傳送指令、即時查看 Claude Code 輸出
- 🔐 敏感操作（寫入、執行、刪除）以 Discord DM + 按鈕確認，安全可控
- ✅ 唯讀操作與網路請求自動批准，不打擾日常使用
- ⚡ 一鍵開啟「全部允許」模式，讓 Claude 全自動執行
- 📋 完整 log 記錄，方便事後追蹤

---

## 快速開始

### 步驟一：安裝前置需求

- Python 3.11+
- Node.js（用來安裝 Claude Code CLI）

```bash
# 安裝 Claude Code
npm install -g @anthropic-ai/claude-code

# 首次登入（完成後 Ctrl-C 離開）
claude
```

```bash
# 安裝 Python 套件
pip install -r requirements.txt
```

---

### 步驟二：建立兩個 Discord Bot

前往 [Discord Developer Portal](https://discord.com/developers/applications)，分別建立以下兩個 Bot。

#### Bot 1 — ClaudeCode Bot（輸出顯示 / 指令傳入）

1. **New Application** → 輸入名稱（例如 `ClaudeCode`）→ **Create**
2. 左側選單 **Bot** → **Reset Token** → 複製 Token（稍後填入 `DISCORD_TOKEN`）
3. 同頁面開啟 **Message Content Intent** → **Save Changes**
4. 左側 **OAuth2** → **URL Generator**
   - Scopes：勾選 `bot`
   - Bot Permissions：勾選 `Read Messages`、`Send Messages`、`Read Message History`
5. 複製產生的 URL，在瀏覽器開啟並邀請 Bot 進入你的伺服器

#### Bot 2 — Bridge Bot（授權確認 / DM 按鈕）

1. **New Application** → 輸入名稱（例如 `ClaudeBridge`）→ **Create**
2. 左側選單 **Bot** → **Reset Token** → 複製 Token（稍後填入 `BRIDGE_TOKEN`）
3. 同頁面開啟 **Message Content Intent** → **Save Changes**
4. 左側 **OAuth2** → **URL Generator**
   - Scopes：勾選 `bot`
   - Bot Permissions：勾選 `Read Messages`、`Send Messages`、`Read Message History`
5. 複製產生的 URL，邀請 Bot 進入你的伺服器

---

### 步驟三：取得你的 Discord 用戶 ID

1. Discord **設定** → **進階** → 開啟**開發者模式**
2. 右鍵點擊自己的名稱 → **複製用戶 ID**

---

### 步驟四：設定環境變數

```bash
copy .env.example .env
```

開啟 `.env` 並填入：

```env
DISCORD_TOKEN=      # ClaudeCode Bot 的 Token
BRIDGE_TOKEN=       # Bridge Bot 的 Token
TARGET_USER_ID=     # 你的 Discord 用戶 ID

CLAUDE_CMD=claude   # Claude Code 啟動指令（通常不需更改）
API_HOST=127.0.0.1
API_PORT=8765
```

---

### 步驟五：啟動

```bash
python main.py
```

成功啟動後會看到：

```
✅ ClaudeCode Bot 上線：ClaudeCode#xxxx
✅ Bridge Bot 上線：ClaudeBridge#xxxx
🟢 Claude Code Bridge 已啟動，Claude Code 正在運行中。
```

---

## 使用方式

### 傳送指令

在 Discord 頻道 @mention ClaudeCode Bot：

```
@ClaudeCode 幫我分析這個資料夾的結構
```

也可以直接私訊 ClaudeCode Bot。

### 速度調整

Claude Code 預設使用 extended thinking（延伸思考），複雜任務可能花費數分鐘。
簡單任務可加上 `/effort low` 降低思考深度：

```
@ClaudeCode 幫我讀這個檔案 /effort low
```

### 完成通知

Claude Code 完成任務後，頻道會顯示：

```
✅ Claude Code 完成回覆，等待下一個指令。
```

---

## 授權確認

Claude Code 每次操作前需要確認。Bridge Bot 會根據操作類型自動處理：

### 自動批准（不發送 DM）

| 操作類型 | 範例 |
|----------|------|
| 讀取檔案 | `Read(~/project/file.py)` |
| 搜尋內容 | `Bash(grep -rn pattern .)` |
| 列出目錄 | `Bash(ls -la)` |
| 查看檔案 | `Bash(head -c 2000 file.py)` |
| 尋找檔案 | `Bash(find . -name *.py)` |
| 網路請求 | `Fetch(url)`、`WebSearch(query)` |

### 發送 DM 詢問（需手動確認）

| 操作類型 | 範例 |
|----------|------|
| 寫入 / 編輯 | `Write(file.py)`、`Edit(file.py)` |
| 執行程式 | `Bash(python script.py)` |
| 刪除檔案 | `Bash(rm -rf ...)` |
| 安裝套件 | `Bash(pip install ...)` |
| Git 操作 | `Bash(git push)` |
| 下載資源 | `Bash(curl ...)` |

需要確認時，Bridge Bot 會私訊你並顯示操作詳情與按鈕：

```
✏️ 寫入 / 編輯檔案
┌──────────────────────────────┐
│ Write(src/main.py)           │
└──────────────────────────────┘
選項
  1. Yes
  2. Yes, and don't ask again this session
  3. No

[ 1. Yes ]  [ 2. Yes, allow... ]  [ ⚡ 全部允許 ]  [ ✕ 取消 ]
```

操作類型圖示：

| 圖示 | 說明 |
|------|------|
| 📖 | 讀取檔案 |
| ⚡ | 執行指令 |
| ✏️ | 寫入 / 編輯檔案 |
| ⚠️ | 執行敏感指令 |
| 🌐 | 網路請求（Fetch / WebFetch） |
| 🔧 | 複合操作（讀取 + 執行） |

逾時 5 分鐘未回覆，自動送出 Ctrl-C 取消。

### 全部允許模式

點擊 **⚡ 全部允許** 按鈕後，後續**所有**操作（包含寫入、執行等）都會自動批准，不再發送 DM。

關閉時，私訊 ClaudeBridge Bot：

```
/auto off
```

---

## Bridge Bot 指令

私訊 ClaudeBridge Bot 可使用以下指令：

| 指令 | 說明 |
|------|------|
| `/help` | 顯示所有指令與按鈕說明 |
| `/auto off` | 關閉全部允許模式，恢復手動授權 |
| `/shutdown` | 正常關閉整個 Claude Code Bridge 系統 |

---

## 關閉系統

有三種方式可以正常關閉：

```
# 方式 1：私訊 ClaudeBridge Bot（推薦，可遠端操作）
/shutdown

# 方式 2：控制台 Ctrl-C

# 方式 3：直接呼叫 API
POST http://localhost:8765/shutdown
```

三種方式都會依序清理：PTY 進程 → uvicorn 伺服器 → Discord bots。

---

## API 參考

FastAPI 自動產生互動文件：`http://localhost:8765/docs`

| 端點 | 說明 |
|------|------|
| `GET /status` | 查詢目前狀態（IDLE / WAITING）及全部允許模式 |
| `GET /screen` | 取得目前終端機畫面（診斷卡住用） |
| `POST /restart` | 重啟 claude 進程 |
| `POST /auto_approve` | 切換全部允許模式（`{"enabled": true/false}`） |
| `POST /shutdown` | 正常關閉整個系統 |
| `POST /output` | PTY → Discord 輸出（內部使用） |
| `POST /prompt` | PTY → Discord 確認提示（內部使用） |
| `POST /reply` | Discord → PTY 授權回覆（內部使用） |
| `POST /input` | Discord → PTY 指令輸入（內部使用） |

---

## Log 記錄

每次啟動會在 `logs/` 目錄建立一份獨立 log 檔（如 `bot_2026-03-23_12-42-55.log`），超過 5 MB 自動 Rotating。

| 層級 | 說明 |
|------|------|
| INFO | 重要事件：Bot 上線、授權流程、自動批准 |
| DEBUG | 詳細追蹤：每行 PTY 輸出的路由決策 |
| WARNING | 靜默超時、PTY 重啟 |
| ERROR | API 呼叫失敗、Discord 發送失敗 |

控制台只顯示 INFO 以上；log 檔記錄全部 DEBUG 細節。

---

## 常見問題

**`PrivilegedIntentsRequired` 錯誤**

Discord Developer Portal → 對應 Bot → Bot 頁面 → 開啟 **Message Content Intent** → Save Changes

**PowerShell 拒絕執行 `claude`**

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

**Claude Code 靜默超過 3 分鐘**

頻道會出現 ⚠️ 警告並附上目前畫面內容，可判斷是否卡在未偵測到的提示。
也可手動查詢：`GET http://localhost:8765/screen`

**支援 Mac / Linux 嗎？**

目前不支援，`winpty` 套件僅限 Windows。

---

## 架構說明

```
[claude（PTY）]
       ↓
 pty_worker/router.py   ← 狀態機，判斷輸出類型
       ↓             ↓
 POST /output    POST /prompt
       ↓             ↓
 FastAPI Server（localhost:8765）
       ↓             ↓
ClaudeCode Bot   Bridge Bot
       ↓             ↓
 Discord 頻道    手機 DM + 按鈕
 （輸出顯示）    （授權確認）
                      ↓
               POST /reply
                      ↓
             方向鍵導航 + Enter → PTY
```

| 元件 | 檔案 | 職責 |
|------|------|------|
| PTY Manager | `pty_worker/manager.py` | 啟動 / 重啟 claude 進程，管理輸入輸出 |
| Screen Renderer | `pty_worker/renderer.py` | pyte 解析終端機控制字元，還原純文字 |
| Output Router | `pty_worker/router.py` | 狀態機判斷輸出類型，呼叫 FastAPI |
| FastAPI Server | `api/server.py` | 協調 PTY ↔ Discord 的所有邏輯 |
| ClaudeCode Bot | `bots/claude_code.py` | 接收指令寫入 PTY，轉發輸出到頻道 |
| Bridge Bot | `bots/bridge.py` | 確認提示以按鈕 DM 通知，回傳授權結果 |

---

## 檔案結構

```
discord_claude_bot/
├── main.py                     # 統一啟動入口
├── logger.py                   # 共用 logging 設定（Rotating file + console）
├── api/
│   ├── models.py               # Pydantic 資料結構
│   ├── state.py                # 全域狀態（含 auto_approve、shutdown_event）
│   └── server.py               # FastAPI 端點
├── pty_worker/
│   ├── manager.py              # PTY 進程管理
│   ├── renderer.py             # pyte 終端機渲染
│   └── router.py               # 輸出路由狀態機
├── bots/
│   ├── claude_code.py          # ClaudeCode Bot
│   └── bridge.py               # Bridge Bot（授權按鈕 + 指令處理）
├── logs/                       # 運行 log（不進 git）
├── requirements.txt
├── .env                        # 環境變數（不進 git）
└── .env.example                # 環境變數範本
```
