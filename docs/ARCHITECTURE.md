# FlowMind AI｜系統架構
> v0.1 個人測試版。從 LINE 私訊辨識行程，先給使用者確認，按下「加入日曆」才嘗試寫入 Google 日曆。

## 1. 系統架構圖

```mermaid
flowchart LR
    U["使用者：LINE 私訊"] -->|"文字訊息／按鈕操作"| L["LINE Messaging API"]

    subgraph FM["FlowMind｜Python + FastAPI"]
        direction TB
        W["Webhook：驗證簽章"]
        R["背景處理：檢查帳號、分流"]
        E["行程辨識與時間驗證"]
        F["LINE 行程卡與回覆"]
        C["日曆寫入與重試判定"]
        D[("SQLite：草稿與狀態")]
        W --> R
        R -->|"文字"| E
        R -->|"確認／忽略"| D
        E -->|"有效草稿"| D
        E -->|"產生卡片或提示"| F
        R -->|"確認且取得寫入權"| C
        C -->|"記錄寫入結果"| D
        C -->|"回覆結果或連結"| F
    end

    L -->|"HTTPS POST /callback"| W
    E <-->|"原文與台北時間／結構化結果"| A["Claude API"]
    C <-->|"透過 Google OAuth 新增或查詢活動"| G["指定的 Google 日曆"]
    F -->|"LINE Reply API"| L
    L -->|"行程卡／結果"| U
```

**三個責任分開：** Claude 負責辨識，SQLite 保存草稿與處理狀態，Google 日曆保存使用者確認後建立的活動。模型本身不能呼叫日曆。

## 2. 一則訊息怎麼變成行程？

```mermaid
sequenceDiagram
    participant U as 使用者
    participant L as LINE
    participant F as FlowMind
    participant A as Claude
    participant D as SQLite
    participant G as Google 日曆

    U->>L: 傳送文字
    L->>F: Webhook 送出訊息
    F->>F: 驗證簽章與請求內容
    F-->>L: 合法請求回 200
    Note over F: 背景檢查一對一來源與白名單
    F->>A: 原文、台北時間、28 天日期對照表
    A-->>F: 結構化辨識結果
    F->>F: 驗證日期、時間與必要欄位
    alt 有可用行程
        F->>D: 建立待確認草稿
        F-->>L: 回覆行程卡
        L-->>U: 顯示「加入日曆／忽略」
        U->>L: 選擇按鈕
        L->>F: Webhook 送出按鈕操作
        F-->>L: 合法請求回 200
        alt 按加入且取得寫入權
            F->>D: 將草稿標為寫入中
            F->>G: 用固定活動 ID 寫入
            G-->>F: 寫入結果
            F->>D: 記錄結果或釋放寫入權
            F-->>L: 回覆成功連結或失敗提示
        else 按忽略且草稿仍待確認
            F->>D: 標為已忽略
            F-->>L: 回覆已忽略
        else 無法取得寫入權或狀態已變更
            F-->>L: 回覆目前狀態
        end
        L-->>U: 顯示操作結果
    else 不是行程、日期無效或辨識失敗
        F-->>L: 回覆對應提示，不建立草稿
        L-->>U: 顯示提示
    end
```

- **時間規則：** 以台灣時間（`Asia/Taipei`）解讀；只有日期可做全天行程。一般行程沒填結束時間，或結束時間不晚於開始，預設一小時；後者會在卡片提醒。Google 的全天結束日不包含當天，由程式換算。
- **每則最多一筆草稿：** 模型收到多個行程時被要求選最早一筆；辨識結果仍以卡片上讓使用者核對的內容為準。卡片不能直接編輯，有誤就忽略並重傳。
- **辨識模型：** 服務預設 `claude-haiku-5-5`、推理設定 `medium`，可由環境變數更換；支援拒答備援的模型才會向 API 啟用備援。

## 3. 草稿狀態與重試

| 狀態 | 意義 |
| --- | --- |
| 待確認（`pending`） | 已有草稿，尚未寫入；可以確認或忽略。 |
| 寫入中（`inserting`） | 相符的 LINE 使用者已確認，程式取得 5 分鐘寫入權。權限有效期間重按不會再呼叫 Google。 |
| 已確認（`confirmed`） | Google 已回覆成功，或讀回並核對為同一筆未取消的活動。 |
| 已忽略（`ignored`） | 通常不再寫入。若先前逾期的請求後來在 Google 成功，保留忽略狀態，但記下活動已建立，避免誤以為日曆沒有資料。 |

SQLite 用條件更新檢查草稿擁有者、狀態及寫入版本。寫入失敗時，只有仍持有寫入權的同一次嘗試能把狀態改回待確認；超過 5 分鐘可重試，但舊請求仍可能完成。每張卡使用固定 Google 活動 ID（`fm` 加草稿編號），若 Google 回報 409，就讀回並查驗草稿編號與取消狀態。這能**降低重複新增風險，不是絕對保證**。逾時或收到錯誤時，先查日曆再重按。舊版草稿也不會自動補寫。

## 4. 程式在哪裡？

| 模組 | 負責什麼 |
| --- | --- |
| [啟動與設定](../flowmind/main.py) · [環境設定](../flowmind/config.py) | 組裝 FastAPI、LINE、Claude、Google 日曆和 SQLite；讀取本機設定。 |
| [Webhook 流程](../flowmind/app.py) · [LINE 串接](../flowmind/line_api.py) | 公開入口是 `POST /callback` 和 `GET /healthz`；驗證 LINE 簽章、檢查白名單、背景處理與回覆。 |
| [辨識](../flowmind/extractor.py) · [資料與時間驗證](../flowmind/models.py) | 把原文交給 Claude，將結構化輸出驗證成 `EventDraft`。 |
| [LINE 卡片](../flowmind/cards.py) · [草稿資料庫](../flowmind/store.py) | 組成確認卡、保存草稿與狀態、限制同一張卡同時寫入。 |
| [Google 日曆串接](../flowmind/calendar_client.py) · [授權工具](../scripts/authorize_google.py) | 使用 OAuth 權杖，新增活動或查驗重試時已存在的活動。 |
| [程式測試](../tests/) · [辨識評估](../eval/run_eval.py) | 前者用模擬外部服務驗流程；後者以 20 則樣本實際呼叫 Claude，比較是否有行程、全天狀態、日期與開始時間，可能收費。 |

## 5. 部署與資料界線

- **部署方式：** 目前文件示範在本機啟動 Uvicorn，用公開 HTTPS 通道接 LINE。背景工作在 FastAPI 行程內，沒有獨立工作佇列。`/healthz` 只表示程式有回應，不驗證 LINE、Claude 或 Google 是否連得通。詳見[設定手冊](SETUP.md)與[實測與試用手冊](ACCEPTANCE.md)。
- **資料去向：** 允許帳號的文字會傳給 Claude；有草稿時，原文與 LINE 使用者 ID 會保留在 SQLite。確認後，原文也會進入 Google 活動說明。忽略不會刪除原文；目前沒有自動清除。不要轉傳敏感內容，也不要把本機憑證或資料庫提交到 Git。
- **這版還沒有：** LINE 群組、Gmail／Discord、改期、衝突提醒，或每位 LINE 使用者各自綁定 Google 日曆。白名單內所有帳號均使用服務設定的同一份日曆。規劃與範圍見 [SPEC](SPEC.md)。
