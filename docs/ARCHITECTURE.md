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
- **狀態轉換是原子操作**：`UPDATE … WHERE status='pending'`，重複點擊不會重複寫入。
- **Google 寫入是冪等的**：活動 ID 固定為 `fm` + 草稿編號，私有屬性 `flowmind_draft_id` 記錄草稿。重試遇到 409 時讀回活動，草稿編號相符且未刪除才回報成功，否則丟出 `CalendarConflict`。已確認但沒存到連結的草稿（服務中途停止），擁有者再按一次即可補完。
- **可替換元件**：extractor、LINE、Calendar 都以介面注入，測試用假物件，不需真實帳號。
