# FlowMind｜從 LINE 訊息建立 Google 日曆行程

把約時間的文字轉傳給 LINE 官方帳號，FlowMind 會用 Claude 整理成一張行程卡。**你按下「加入日曆」後，才會新增活動。**

[產品需求與驗收](PRD.md) · [時間規則與範圍](docs/SPEC.md) · [架構與流程圖](docs/ARCHITECTURE.md) · [測試範例](eval/samples.jsonl)

## 使用範例

假設今天是 2026 年 12 月 16 日，星期三。你傳給助理的訊息是「下禮拜三晚上七點在公館聚餐」。預期會收到這樣的卡片。

```text
📅 偵測到新行程
聚餐
🕐 12/23（三） 19:00–20:00
📍 公館

[ ✅ 加入日曆 ]  [ ❌ 忽略 ]
```

- **時間正確**就按「加入日曆」，成功後會收到確認訊息和 Google 回傳的行程連結。
- **內容有誤**就按「忽略」，補齊資訊後再傳一次。卡片目前無法直接編輯。
- **只寫日期**會建立全天草稿。有開始時間但沒寫結束時間時，預設一小時。所有時間都以台灣時間解讀。

> **v0.1 個人測試版**只接收一對一文字，每則最多一筆草稿。所有允許的 LINE 帳號都寫入同一個 Google 日曆。群組、Gmail、Discord、改期和衝突提醒仍在規劃中。

## 先在本機測試

使用 Python 3.12 以上版本。以下指令適用於 Windows PowerShell。已下載專案時，直接從專案根目錄執行建立虛擬環境的步驟。

```powershell
git clone https://github.com/Ruijun711/FlowMind-AI-.git
Set-Location FlowMind-AI-
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

測試以模擬服務取代 LINE、Claude 和 Google，無須帳號或金鑰。通過測試只代表程式流程符合測試案例，模型準確率和手機操作需要另外驗證。

## 接上自己的帳號

第一次設定建議照 [FM-06 設定手冊](docs/SETUP.md) 逐步操作，包含建立 LINE 官方帳號、Google 測試日曆、HTTPS 通道與疑難排解。以下是精簡版。

### 1. 設定本機環境

首次設定時，在專案根目錄建立 `.env`，已有設定則保留原檔。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

| 設定項目 | 用途及設定方式 |
| --- | --- |
| `LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN` | 從 [LINE Developers](https://developers.line.biz/console/) 的 Messaging API 頻道取得，分別用於驗證來源與回覆訊息。 |
| `ANTHROPIC_API_KEY` | 使用 [Claude Console](https://console.anthropic.com/) 的 API 金鑰。辨識訊息可能產生費用。 |
| `ALLOWED_LINE_USER_IDS` | 首次可留空。取得自己的 LINE 使用者 ID 後再填入。多個 ID 用逗號分隔，建議只填本人。 |
| `CLAUDE_MODEL`、`CLAUDE_EFFORT` | 服務使用的模型與推理設定，預設值見 [.env.example](.env.example)。實際可用性需以帳號測試。 |
| `GOOGLE_TOKEN_PATH`、`GOOGLE_CALENDAR_ID` | 預設讀取 `token.json`，寫入授權帳號的 `primary` 日曆。建議先指定私人測試日曆的 ID。 |
| `FLOWMIND_DB_PATH` | SQLite 草稿資料庫，預設為 `flowmind.db`。 |

留空或只有空白的設定項目一律視為未填，改用預設值。`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN` 沒有預設值，留空時服務拒絕啟動，錯誤訊息只寫出缺少的項目名稱。`ANTHROPIC_API_KEY` 留空或只有空白時視同沒有設定，改為嘗試其他可用的憑證。已經存在的系統環境變數優先於 `.env`，服務與評估腳本都照這個順序；評估指令中的 `--no-override` 就是為此。

### 2. 授權 Google 日曆

在 [Google Cloud Console](https://console.cloud.google.com/) 啟用 Google Calendar API，設定 OAuth 同意畫面並建立桌面應用程式用戶端。下載設定檔，放在根目錄並命名為 `credentials.json`。在瀏覽器選擇要授權的 Google 帳號。

```powershell
.\.venv\Scripts\python.exe scripts\authorize_google.py
```

授權程式使用 `calendar.events` 權限，預設產生 `token.json`。若自訂權杖路徑，請把 `credentials.json` 和新的輸出路徑依序傳給腳本，並同步更新 `GOOGLE_TOKEN_PATH`。

### 3. 啟動並接收 LINE 訊息

```powershell
.\.venv\Scripts\python.exe -m uvicorn flowmind.main:app --host 127.0.0.1 --port 8000
```

1. 在另一個終端機執行 `Invoke-RestMethod http://127.0.0.1:8000/healthz`。回傳 `ok = True` 表示服務已啟動，尚未驗證外部帳號。
2. 讓可公開存取的 HTTPS 網址轉送到本機的 8000 埠。在 LINE 頻道填入 Webhook URL `https://<你的網域>/callback`，驗證後啟用 Webhook。
3. 加官方帳號為好友並私訊「你好」。若白名單仍為空，助理會回覆你的 LINE 使用者 ID。填入 `ALLOWED_LINE_USER_IDS` 後重新啟動服務。
4. 傳「明天晚上七點半在西門站集合」，先核對卡片，再按「加入日曆」，到指定日曆確認日期、時間、地點與筆數。

## 評估辨識準確率

以下指令會把 [20 則人工編寫的訊息](eval/samples.jsonl) 送到 Claude API，**可能產生費用**。只需設定 Claude 金鑰，無須啟動伺服器。透過 `dotenv` 載入本機設定。

```powershell
.\.venv\Scripts\python.exe -m dotenv -f .env run --no-override -- .\.venv\Scripts\python.exe eval\run_eval.py
```

若要保存這次付費執行的結果，在指令最後加上 `--out eval\results\<日期>.json`。單題呼叫失敗會算答錯並繼續跑完。第 5 題的星期與日期互相矛盾，結果會另外列出。完整的實測與試用流程見 [實測與試用手冊](docs/ACCEPTANCE.md)。

基準時間固定為 2026-12-16 10:00（台北）。至少 **18/20** 才達標。計分檢查是否有行程、全天狀態、日期及開始時間，不評標題、地點或結束時間。評估的模型只看 `--model` 和 `--effort` 參數（預設 `claude-haiku-5-5`、`medium`），不讀 `.env` 的 `CLAUDE_MODEL`，開始呼叫前會先印出模型。要比較其他模型，例如加上 `--model claude-haiku-5-5 --out eval\results\haiku.json`。`claude-haiku-5-5` 不支援拒答時自動改用備援模型，被拒絕時直接算辨識失敗。

## 資料流與已知限制

- **轉傳前先看內容。** 允許使用者送來的文字會傳給 Claude。產生草稿後，原文和 LINE 使用者 ID 會留在 SQLite。按「忽略」只變更狀態，目前沒有自動清除機制。
- **確認前先看日曆分享權限。** 新增活動時，完整原文會寫進活動說明，能看活動詳情的人可能讀到原文。避免轉傳敏感資料。
- **保護本機檔案。** 不要提交 `.env`、Google 授權檔、資料庫或真實對話。若改用自訂檔名，另行確認 Git 已排除。
- **失敗時先查日曆。** 每張卡片對應固定的 Google 活動 ID。寫入進行中（最長 5 分鐘），同一張卡片的其他點擊會收到「正在加入」，不會再次發起寫入。若前一次已失敗，或超過 5 分鐘仍未結束，可以重按，但先前的請求仍可能完成。重試時若 Google 回報這個 ID 已存在，助理會讀回活動並核對是同一張卡片，以降低重複新增的機會。Google 不保證永遠偵測到 ID 重複，也不保證保留已刪除活動的紀錄，所以收到失敗或逾時訊息時，請先查看日曆，確認沒有這筆行程再重按。卡片忽略後才寫入成功時，再按這張卡片會提醒活動已建立。更新前建立的卡片不會自動加入日曆，請重新轉傳。
- **跨年日期會顯示年份**，例如在 2026 年看到「2027/1/8」。模型給的結束時間不晚於開始時間時，卡片會提醒已改成一小時。
- **沒收到卡片時**，檢查白名單、Webhook 和伺服器紀錄。辨識耗時過久也可能導致 LINE 回覆失敗。
