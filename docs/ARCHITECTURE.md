# FlowMind 架構（v0.1）

```mermaid
sequenceDiagram
    participant U as 使用者 (LINE)
    participant L as LINE Platform
    participant A as FlowMind (FastAPI)
    participant C as Claude API
    participant D as SQLite
    participant G as Google Calendar

    U->>L: 轉傳訊息
    L->>A: POST /callback (簽章)
    A-->>L: 200 OK（背景處理）
    A->>C: 訊息 + 現在時間 → 結構化行程
    C-->>A: EventDraft JSON
    A->>D: 存草稿 (pending)
    A->>L: 回覆確認卡片
    U->>L: 按「加入日曆」
    L->>A: postback action=confirm&id=…
    A->>D: pending → confirmed（只成功一次）
    A->>G: events.insert
    A->>L: 回覆日曆連結
```

## 模組

| 檔案 | 責任 |
|---|---|
| `flowmind/config.py` | 讀取環境變數 |
| `flowmind/models.py` | `EventDraft` 資料結構與時間驗證 |
| `flowmind/extractor.py` | 呼叫 Claude，把訊息轉成 `EventDraft` |
| `flowmind/store.py` | SQLite 草稿與狀態（pending / confirmed / ignored） |
| `flowmind/line_api.py` | LINE 簽章驗證、回覆訊息 |
| `flowmind/cards.py` | 確認卡片（Flex Message） |
| `flowmind/calendar_client.py` | Google Calendar 寫入 |
| `flowmind/app.py` | Webhook 路由與流程 |
| `scripts/authorize_google.py` | 一次性 Google 授權，產生 `token.json` |
| `eval/run_eval.py` | 20 則範例訊息的準確率評估 |

## 設計決策

- **AI 只產生草稿**：一定經過使用者按鈕確認才寫入日曆。
- **先回 200 再處理**：LINE webhook 要求快速回應，Claude 呼叫放在背景任務。
- **狀態轉換是原子操作**：`UPDATE … WHERE status=…` 條件式更新，搭配下方的寫入租約，降低重複點擊造成重複寫入的機會。
- **Google 寫入盡量冪等**：活動 ID 固定為 `fm` + 草稿編號，私有屬性 `flowmind_draft_id` 記錄草稿。確認時以 `claim_insert` 取得 5 分鐘租約（狀態 `inserting`），租約有效期間只有持有者呼叫 Google。失敗時 `release_insert` 只在租約仍屬於自己時改回 `pending`，否則回覆目前狀態。成功時 `finish_insert` 記錄活動已存在：待確認或寫入中改為 `confirmed`，已確認保留第一個連結，已忽略維持忽略，但記下 `calendar_written`，之後再按這張卡片仍提醒活動已建立。租約逾期後新的嘗試可以開始，舊請求仍可能在 Google 完成。服務中途停止時，租約過期後擁有者可再按一次。重試遇到 409 時讀回活動，草稿編號相符且未刪除才回報成功，否則丟出 `CalendarConflict`。`write_version` 為 0 的舊草稿不自動寫入。錯誤紀錄只寫例外類型與合法的 HTTP 狀態碼，Claude 拒絕辨識時不記錄服務端說明。Google 不保證永遠偵測 ID 重複或保留已刪除活動，因此這是降低風險，不是絕對保證。
- **可替換元件**：extractor、LINE、Calendar 都以介面注入，測試用假物件，不需真實帳號。
