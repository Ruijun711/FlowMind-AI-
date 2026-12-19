# FM-06 設定手冊｜讓手機上的 LINE 接到 FlowMind

照這份手冊做完後，你可以在手機 LINE 私訊自己的官方帳號，收到行程卡片，按下後寫進 Google 私人測試日曆。

- **可以先做**：在 FM-05 之前完成第 1 到 8 步的接通測試。
- **正式驗收**：完成 FM-05、選定模型後，再依 [實測手冊](ACCEPTANCE.md#fm-06--手機端到端驗收) 進行 FM-06。

LINE、Google 和 Cloudflare 的網頁介面常改版，按鈕名稱可能和這裡略有不同，以各自的官方說明為準。

## 開始前

| 項目 | 說明 |
| --- | --- |
| 時間 | 第一次約 60 到 90 分鐘 |
| 帳號 | LINE 個人帳號（手機）、Google 帳號（**建議另開一個測試用帳號**，原因見下方隱私說明）、Claude Console 帳號 |
| 費用 | LINE 免費方案、Google 日曆 API、Cloudflare 臨時通道都不收費。**白名單內的一對一文字訊息，每則會送 Claude 解析一次，會產生費用**；陌生人和群組訊息不會。建議先完成 FM-05 選定模型 |
| 電腦 | 這台 Windows 電腦，驗收期間保持開機、連網、不睡眠 |
| 專案 | 已照 [README](../README.md#先在本機測試) 安裝 Python 3.12 以上、建立 `.venv` 並通過離線測試 |

以下所有指令都在 **flowmind 專案根目錄**（有 `README.md`、`requirements.txt` 的那層）的 PowerShell 執行。先確認環境已就緒，應顯示 `True`：

```powershell
Test-Path .\.venv\Scripts\python.exe
```

### 隱私：哪些資料會送到哪裡

- **Claude**：白名單使用者傳來的文字原文會送到 Claude API 解析，**不論最後有沒有按「加入日曆」**。
- **Google 日曆**：按下「加入日曆」後，活動說明會包含完整原文。
- **本機資料庫**：`flowmind.db` 會保存原文與 LINE 使用者 ID。
- **Google 授權範圍**：授權的是 `calendar.events`，可以檢視和編輯這個 Google 帳號能存取的**所有日曆**上的活動。指定測試日曆只決定程式寫到哪裡，不會把授權縮小到那個日曆。所以建議用另開的測試 Google 帳號。

**驗收一律用虛構的訊息**，不要轉傳真實私人對話、電話、地址、客戶資料或機密內容。

### 保密規則

- 金鑰、權杖和授權檔只放在本機 `.env`、`credentials.json`、`token.json`。Git 會略過這些檔案，但雲端硬碟同步、手動複製或壓縮分享仍會帶走它們。專案資料夾不要放在會自動同步的雲端資料夾。
- 不要貼到聊天、截圖或任何文件裡，也不要傳給開發者。開發者只需要知道「填好了沒」。
- LINE 使用者 ID、日曆 ID、授權網址和終端機畫面也不要未遮蔽就分享。
- 若懷疑外流，立刻依最後一節作廢重發，更新 `.env` 後重新啟動服務。

### 什麼時候要重新啟動

FlowMind 只在啟動時讀一次設定。

| 你做了什麼 | 重啟 FlowMind（第 4 步） | 通道（第 5 步） |
| --- | --- | --- |
| 修改 `.env` 任何一項（金鑰、白名單、日曆 ID、模型） | **需要** | 不用動 |
| 重新執行 Google 授權（同一個 `token.json`） | 不用 | 不用動 |
| 重開通道 | 不用 | 網址會變，**要更新 LINE 的 Webhook URL**（第 6 步） |

整體順序：

```text
1 LINE 官方帳號與頻道 → 2 Google 測試日曆與授權 → 3 填 .env
→ 4 啟動服務 → 5 HTTPS 通道 → 6 設定 Webhook → 7 手機加好友並取得使用者 ID → 8 試傳
```

## 1. 建立 LINE 官方帳號與 Messaging API 頻道

1. 到 [LINE Official Account Manager](https://manager.line.biz/) 用 LINE 帳號登入，建立一個新的官方帳號。名稱可用「FlowMind 測試」，之後可改。方案選免費方案即可。
2. 進入這個官方帳號，到「設定 → Messaging API」，按「啟用 Messaging API」。第一次會要求選擇或建立「服務提供者（Provider）」，填自己的名字即可。
3. 同一個官方帳號，到「設定 → 回應設定」：
   - **Webhook**：開啟。
   - **自動回應訊息**：關閉。否則官方帳號會自己回罐頭訊息，和 FlowMind 的回覆混在一起。
   - **加入好友的歡迎訊息**：開或關都可以。
4. 到 [LINE Developers Console](https://developers.line.biz/console/)，點剛才的 Provider，再點同名的頻道（Messaging API channel）。
   - 「Basic settings」分頁：**Channel secret**，用來確認訊息真的來自 LINE，填進 `.env` 的 `LINE_CHANNEL_SECRET`。
   - 「Messaging API」分頁最下方：**Channel access token (long-lived)** 按「Issue」，用來讓 FlowMind 回覆訊息，填進 `LINE_CHANNEL_ACCESS_TOKEN`。
   - 同一頁有官方帳號的 **QR code**，第 7 步會用到。

## 2. 準備 Google 私人測試日曆與授權

### 2-1 建立私人測試日曆

驗收會反覆新增活動，**不要用主要日曆**。

1. 用電腦開 [Google 日曆](https://calendar.google.com/)，左側「其他日曆」旁的「＋」→「建立新日曆」，名稱如「FlowMind 測試」。
2. 建好後進這個日曆的「設定」，在「整合日曆」找到 **日曆 ID**（通常是一長串字加 `@group.calendar.google.com`），等一下填進 `GOOGLE_CALENDAR_ID`。
3. 確認這個日曆沒有分享給其他人。

### 2-2 建立 Google Cloud 專案與 OAuth 用戶端

1. 到 [Google Cloud Console](https://console.cloud.google.com/) 建立新專案，名稱如「flowmind-test」。不需要綁信用卡。
2. 「API 和服務 → 程式庫」搜尋 **Google Calendar API**，按「啟用」。
3. 設定 OAuth 同意畫面（新版介面稱為「Google Auth Platform」）：
   - 使用者類型選 **外部（External）**，發布狀態維持 **測試中（Testing）**。
   - 應用程式名稱、聯絡信箱填自己的即可。
   - 在「測試使用者」加入**你要授權的 Google 帳號**，沒加會無法登入。
4. 建立 OAuth 用戶端：應用程式類型選 **電腦版應用程式（Desktop app）**。建立後下載 JSON 檔。
5. 改檔名前，先在檔案總管上方「檢視」勾選「**副檔名**」，否則容易改成 `credentials.json.json`。在下載資料夾把檔案改名為 `credentials.json`，再移到 flowmind 專案根目錄。
6. 確認檔案位置正確、而且 Git 會略過它，兩個指令依序應顯示 `True` 和 `credentials.json`：

   ```powershell
   Test-Path .\credentials.json
   git check-ignore credentials.json
   ```

### 2-3 執行授權

```powershell
.\.venv\Scripts\python.exe scripts\authorize_google.py
```

瀏覽器會打開 Google 登入頁。選剛才加為測試使用者的帳號。因為 App 還在測試狀態，會看到「Google 尚未驗證這個應用程式」，這是正常的：點「繼續」，並允許管理日曆活動。終端機顯示「已儲存 token.json」就完成了。

> **授權約 7 天會失效。** Google 的授權有兩層：短效的存取權杖過期時，FlowMind 會自動更新；但測試中的外部 App，用來更新的權杖本身約 7 天就失效，這時只能重新執行上面的授權指令（不需要重啟 FlowMind）。驗收盡量在授權後一週內做完。

## 3. 填寫 .env

用 VS Code 打開專案根目錄的 `.env`（沒有的話先執行 `Copy-Item .env.example .env`），填入：

| 項目 | 填什麼 |
| --- | --- |
| `LINE_CHANNEL_SECRET` | 第 1 步的 Channel secret |
| `LINE_CHANNEL_ACCESS_TOKEN` | 第 1 步的 Channel access token |
| `ANTHROPIC_API_KEY` | Claude Console 建立的 API 金鑰 |
| `GOOGLE_CALENDAR_ID` | 第 2-1 步的測試日曆 ID，**不要留 `primary` 或空白**，兩者都會寫進主要日曆 |
| `CLAUDE_MODEL` | FM-05 選定的模型；還沒跑 FM-05 就維持 `claude-opus-5-5` |
| `ALLOWED_LINE_USER_IDS` | 先留空，第 7 步再填 |

其他項目維持預設。等號前後不要加空格或引號，存檔。

**電腦上已有的同名環境變數會蓋過 `.env`。** 例如以前設過 `GOOGLE_CALENDAR_ID=primary`，即使 `.env` 填了測試日曆，仍會寫進主要日曆。執行下面的指令檢查，只會列出名稱、不會顯示內容；**沒有任何輸出才是正確的**：

```powershell
Get-ChildItem Env: | Where-Object Name -Match '^(LINE_CHANNEL_SECRET|LINE_CHANNEL_ACCESS_TOKEN|GOOGLE_CALENDAR_ID|GOOGLE_TOKEN_PATH|ALLOWED_LINE_USER_IDS|ANTHROPIC_API_KEY|CLAUDE_MODEL|CLAUDE_EFFORT|FLOWMIND_DB_PATH)$' | Select-Object Name
```

有列出名稱時，先在這個視窗用 `Remove-Item Env:名稱` 移除，這只對目前這個視窗有效，所以第 4 步請沿用這個視窗。若每次開新視窗都會出現，多半是系統設定裡的永久變數（也可能來自 PowerShell 設定檔或啟動它的程式）：確認不是其他程式需要的，再到「控制台 → 系統 → 進階系統設定 → 環境變數」刪除，然後重開 PowerShell。

最後確認 Git 會略過 `.env`，應顯示 `.env`：

```powershell
git check-ignore .env
```

## 4. 啟動 FlowMind

沿用第 3 步做過環境變數檢查的 PowerShell 視窗，在專案根目錄執行，**這個視窗保持開著**（之後稱為第一個視窗）。若改開新視窗，先重做第 3 步的環境變數檢查：

```powershell
.\.venv\Scripts\python.exe -m uvicorn flowmind.main:app --host 127.0.0.1 --port 8000
```

- 看到 `Uvicorn running on http://127.0.0.1:8000` 就是啟動成功。
- 若看到「LINE_CHANNEL_SECRET 未設定，請在 .env 填入後再啟動」之類的錯誤，回第 3 步補上並存檔，再執行一次。
- 另開一個視窗執行下面的指令，顯示 `True` 表示服務正常：

  ```powershell
  (Invoke-RestMethod http://127.0.0.1:8000/healthz).ok
  ```

## 5. 建立 HTTPS 通道

LINE 只能把訊息送到公開的 HTTPS 網址，所以要用通道把網址轉到這台電腦的 8000 埠。這裡用 Cloudflare 的臨時通道，不需要註冊帳號。

1. 第一次使用先安裝（只要一次）。先執行 `winget --version`，有顯示版本號再安裝：

   ```powershell
   winget install --id Cloudflare.cloudflared
   ```

   安裝後關掉並重開 PowerShell。若 `winget` 不存在，到 Microsoft Store 更新「應用程式安裝程式（App Installer）」，或從 [Cloudflare 官方下載頁](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/) 下載 Windows 版。

2. 開第二個 PowerShell 視窗執行，**這個視窗也保持開著**：

   ```powershell
   cloudflared tunnel --url http://127.0.0.1:8000
   ```

3. 輸出中會有一行完整網址，形如 `https://abc-def-ghi.trycloudflare.com`，這就是你的公開網址。

注意：

- **每次重開通道網址都會變**，變了就要回第 6 步更新 Webhook URL。
- 臨時通道只適合測試，沒有穩定性保證。之後要長期使用再考慮固定網址或雲端主機。
- 網址公開後，任何人都能連到這台電腦上的 FlowMind。服務只有兩個功能入口：`POST /callback` 沒有正確的 LINE 簽章一律拒絕（HTTP 400），也不會呼叫 Claude；`GET /healthz` 只回答服務是否在線。程式框架預設的 API 文件頁面都已關閉。

## 6. 設定 Webhook

1. 回到 LINE Developers Console 的頻道，「Messaging API」分頁。
2. **Webhook URL**：把第 5 步的完整網址整段貼上，直接在最後加上 `/callback`，例如 `https://abc-def-ghi.trycloudflare.com/callback`。開頭只會有一個 `https://`。按「Update」。
3. 按「Verify」，顯示 **Success** 即可。
4. 確認 **Use webhook** 是開啟的。

Verify 成功只代表 LINE 找得到 FlowMind、而且 Channel secret 正確，**不代表 FlowMind 能回覆**。回覆用的是 access token，要到第 7 步傳訊息才知道。

## 7. 手機加好友並取得自己的使用者 ID

1. 用手機 LINE 掃第 1 步的 QR code，加官方帳號為好友。
2. 私訊「你好」。因為白名單還是空的，助理會回覆：

   ```text
   這個助理目前只開放測試帳號。
   你的 LINE 使用者 ID：U……
   ```

   收到這則回覆，代表 access token 也正確。
3. 把 `U` 開頭的那串 ID 填進 `.env` 的 `ALLOWED_LINE_USER_IDS`，存檔。
4. 回第一個視窗按 `Ctrl+C` 停止服務，再執行第 4 步的指令重新啟動。通道視窗不用動。

## 8. 試傳第一則行程

1. 按下「加入日曆」前，再確認一次 `.env` 的 `GOOGLE_CALENDAR_ID` 是測試日曆，且第 3 步的環境變數檢查沒有輸出。
2. 手機私訊「明天晚上七點半在西門站集合」。
3. 約幾秒到十幾秒後應收到確認卡片。核對日期時間地點，按「加入日曆」。
4. 收到「✅ 已加入日曆」和連結後，打開 Google **測試日曆**確認有這一筆，主要日曆沒有。

接通成功。完成 FM-05 後即可進行 [FM-06 正式驗收](ACCEPTANCE.md#fm-06--手機端到端驗收)。驗收時第一個視窗會印出 `timing kind=text ...` 這類紀錄，表格需要的數字就從這裡抄，紀錄裡不含訊息原文或使用者 ID。

### 收到「寫入 Google 日曆失敗或沒有回應」時

這則訊息代表 FlowMind **無法確定有沒有寫進去**：可能是授權過期、網路逾時，也可能 Google 其實已經寫入，只是回應沒傳回來。照順序處理：

1. **先打開測試日曆看**。已經有這一筆，就不要再按。
2. 沒有這一筆，而且授權已超過約一週，重新執行第 2-3 步的授權。
3. 回到**原本那張卡片**再按一次「加入日曆」。**不要重新轉傳同一則訊息**，那會產生新卡片，可能造成重複活動。

## 疑難排解

先看第一個視窗（FlowMind）最新的幾行紀錄，再對照下表。

| 狀況 | 可能原因與檢查 |
| --- | --- |
| Webhook Verify 失敗 | 服務或通道沒開著；網址結尾少了 `/callback` 或多了一個 `https://`；FlowMind 視窗出現 `400` 時，多半是 `LINE_CHANNEL_SECRET` 填錯（改完要重啟） |
| 傳訊息完全沒回應，FlowMind 視窗也沒有新紀錄 | LINE 沒送到：Webhook URL 是否為**目前**的通道網址加 `/callback`、Use webhook 是否開啟、通道視窗是否還開著 |
| 傳訊息沒回應，但 FlowMind 視窗有 `LINE reply failed: HTTPStatusError status=401` | `LINE_CHANNEL_ACCESS_TOKEN` 填錯或已作廢，重新發行後填入並重啟 |
| 紀錄出現 `reply_ok=False` | 回覆沒有取得 LINE 的成功確認，可能是處理太久。先看手機有沒有收到，再告訴開發者 |
| 收到官方帳號的罐頭回覆 | 第 1 步的「自動回應訊息」沒關 |
| 一直收到「只開放測試帳號」 | `ALLOWED_LINE_USER_IDS` 是否填對、存檔後是否重啟服務 |
| 收到「暫時無法辨識」 | Claude 金鑰是否填好、Console 是否還有額度 |
| 收到「寫入 Google 日曆失敗或沒有回應」 | 照上一節「收到寫入失敗時」的順序處理；另確認 `GOOGLE_CALENDAR_ID` 正確、授權的帳號擁有這個日曆 |
| 活動跑到主要日曆 | `GOOGLE_CALENDAR_ID` 是 `primary` 或空白，或被同名環境變數蓋過（第 3 步檢查）；改完要重啟 |
| 授權時說找不到 `credentials.json` | 檔名可能是 `credentials.json.json`，打開副檔名顯示後再確認 |

## 驗收結束後

- 兩個視窗按 `Ctrl+C` 關閉服務和通道。通道一關，網址就失效。
- 不再測試時，可以在 LINE Official Account Manager 的回應設定關閉 Webhook。
- 測試日曆可以保留給下次用，或在 Google 日曆設定中刪除。
- 專案根目錄的 `flowmind.db` 存有轉傳原文和 LINE 使用者 ID，不需要時可刪除（Git 已略過）。
- **金鑰外流時**，作廢後更新 `.env` 並重新啟動服務：
  - LINE：在 Developers Console 重新發行 Channel secret 與 access token。
  - Google：在 Cloud Console 刪除 OAuth 用戶端、刪掉本機 `token.json`，再到 [Google 帳戶權限](https://myaccount.google.com/permissions) 移除這個 App 的存取權。
  - Claude：在 Console 刪除該金鑰，另建新的。
