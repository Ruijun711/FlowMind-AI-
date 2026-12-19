# FM-06 設定手冊｜讓手機上的 LINE 接到 FlowMind

照這份手冊做完後，你可以在手機 LINE 私訊自己的官方帳號，收到行程卡片，按下後寫進 Google 私人測試日曆。設定完成後，再依 [實測手冊](ACCEPTANCE.md#fm-06--手機端到端驗收) 的 FM-06 驗收。

LINE、Google 和 Cloudflare 的網頁介面常改版，按鈕名稱可能和這裡略有不同，以各自的官方說明為準。

## 開始前

| 項目 | 說明 |
| --- | --- |
| 時間 | 第一次約 60 到 90 分鐘 |
| 帳號 | LINE 個人帳號（手機）、Google 帳號、Claude Console 帳號 |
| 費用 | LINE 免費方案、Google 日曆 API、Cloudflare 臨時通道都不收費。**每則文字訊息會呼叫一次 Claude，會產生費用**，建議先完成 FM-05 選定模型 |
| 電腦 | 這台 Windows 電腦，驗收期間要保持開機、連網、不睡眠 |

**保密規則**

- 金鑰、權杖和授權檔只放在本機 `.env`、`credentials.json`、`token.json`，這些檔案 Git 都會略過。
- 不要貼到聊天、截圖或任何文件裡，也不要傳給開發者。開發者只需要知道「填好了沒」。
- 若懷疑外流，到對應的主控台作廢後重新發行（見最後一節）。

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
   - 「Basic settings」分頁：找到 **Channel secret**，等一下填進 `.env` 的 `LINE_CHANNEL_SECRET`。
   - 「Messaging API」分頁最下方：**Channel access token (long-lived)** 按「Issue」，產生的字串填進 `LINE_CHANNEL_ACCESS_TOKEN`。
   - 同一頁有官方帳號的 **QR code**，第 7 步會用到。

## 2. 準備 Google 私人測試日曆與授權

### 2-1 建立私人測試日曆

驗收會反覆新增活動，**不要用主要日曆**。

1. 用電腦開 [Google 日曆](https://calendar.google.com/)，左側「其他日曆」旁的「＋」→「建立新日曆」，名稱如「FlowMind 測試」。
2. 建好後進這個日曆的「設定」，在「整合日曆」找到 **日曆 ID**（通常是一長串字加 `@group.calendar.google.com`），等一下填進 `GOOGLE_CALENDAR_ID`。
3. 確認這個日曆沒有分享給其他人。活動說明會包含你轉傳的完整原文。

### 2-2 建立 Google Cloud 專案與 OAuth 用戶端

1. 到 [Google Cloud Console](https://console.cloud.google.com/) 建立新專案，名稱如「flowmind-test」。不需要綁信用卡。
2. 「API 和服務 → 程式庫」搜尋 **Google Calendar API**，按「啟用」。
3. 設定 OAuth 同意畫面（新版介面稱為「Google Auth Platform」）：
   - 使用者類型選 **外部（External）**，發布狀態維持 **測試中（Testing）**。
   - 應用程式名稱、聯絡信箱填自己的即可。
   - 在「測試使用者」加入**你自己要授權的 Google 帳號**，沒加會無法登入。
4. 建立 OAuth 用戶端：應用程式類型選 **電腦版應用程式（Desktop app）**。建立後下載 JSON 檔。
5. 把下載的檔案改名為 `credentials.json`，放到 flowmind 專案根目錄。

### 2-3 執行授權

在專案根目錄的 PowerShell 執行：

```powershell
.\.venv\Scripts\python.exe scripts\authorize_google.py
```

瀏覽器會打開 Google 登入頁。選剛才加為測試使用者的帳號。因為 App 還在測試狀態，會看到「Google 尚未驗證這個應用程式」，這是正常的：點「繼續」，並允許管理日曆活動。終端機顯示「已儲存 token.json」就完成了。

> **測試狀態的授權約 7 天會失效。** Google 對測試中的外部 App 發出的更新權杖有效期約 7 天。過期後按「加入日曆」會收到「寫入 Google 日曆失敗或沒有回應」，日曆不會有新活動。這時重新執行上面的授權指令即可。驗收盡量在授權後一週內做完。

## 3. 填寫 .env

用 VS Code 打開專案根目錄的 `.env`（沒有的話先執行 `Copy-Item .env.example .env`），填入：

| 項目 | 填什麼 |
| --- | --- |
| `LINE_CHANNEL_SECRET` | 第 1 步的 Channel secret |
| `LINE_CHANNEL_ACCESS_TOKEN` | 第 1 步的 Channel access token |
| `ANTHROPIC_API_KEY` | Claude Console 建立的 API 金鑰 |
| `GOOGLE_CALENDAR_ID` | 第 2-1 步的測試日曆 ID，**不要留 `primary`** |
| `CLAUDE_MODEL` | FM-05 選定的模型；還沒跑 FM-05 就維持 `claude-opus-5-5` |
| `ALLOWED_LINE_USER_IDS` | 先留空，第 7 步再填 |

其他項目維持預設。等號前後不要加空格或引號，存檔。

## 4. 啟動 FlowMind

開第一個 PowerShell 視窗，在專案根目錄執行，**這個視窗保持開著**：

```powershell
.\.venv\Scripts\python.exe -m uvicorn flowmind.main:app --host 127.0.0.1 --port 8000
```

- 看到 `Uvicorn running on http://127.0.0.1:8000` 就是啟動成功。
- 若看到「LINE_CHANNEL_SECRET 未設定」之類的錯誤，回第 3 步補上並存檔，再執行一次。
- 另開一個視窗執行 `Invoke-RestMethod http://127.0.0.1:8000/healthz`，回傳 `ok : True` 表示服務正常。

## 5. 建立 HTTPS 通道

LINE 只能把訊息送到公開的 HTTPS 網址，所以要用通道把網址轉到這台電腦的 8000 埠。這裡用 Cloudflare 的臨時通道，不需要註冊帳號。

1. 第一次使用先安裝（只要一次）：

   ```powershell
   winget install --id Cloudflare.cloudflared
   ```

   安裝後關掉並重開 PowerShell，讓系統找得到 `cloudflared`。

2. 開第二個 PowerShell 視窗執行，**這個視窗也保持開著**：

   ```powershell
   cloudflared tunnel --url http://127.0.0.1:8000
   ```

3. 輸出中會有一行 `https://<一串隨機字>.trycloudflare.com`，這就是你的公開網址。

注意：

- **每次重開通道網址都會變**，變了就要回第 6 步更新 Webhook URL。
- 臨時通道只適合測試，沒有穩定性保證。之後要長期使用再考慮固定網址或雲端主機。
- 網址公開後，任何人都能送請求到這台電腦，但沒有正確的 LINE 簽章一律拒絕（HTTP 400），也不會呼叫 Claude。

## 6. 設定 Webhook

1. 回到 LINE Developers Console 的頻道，「Messaging API」分頁。
2. **Webhook URL** 填 `https://<第 5 步的網址>/callback`，記得結尾的 `/callback`，按「Update」。
3. 按「Verify」，顯示 **Success** 即可。失敗時依序確認：第 4 步的服務還開著、第 5 步的通道還開著、網址有加 `/callback`。
4. 確認 **Use webhook** 是開啟的。

## 7. 手機加好友並取得自己的使用者 ID

1. 用手機 LINE 掃第 1 步的 QR code，加官方帳號為好友。
2. 私訊「你好」。因為白名單還是空的，助理會回覆：

   ```text
   這個助理目前只開放測試帳號。
   你的 LINE 使用者 ID：U……
   ```

3. 把 `U` 開頭的那串 ID 填進 `.env` 的 `ALLOWED_LINE_USER_IDS`，存檔。
4. 回第一個視窗按 `Ctrl+C` 停止服務，再執行第 4 步的指令重新啟動。通道視窗不用動。

## 8. 試傳第一則行程

1. 手機私訊「明天晚上七點半在西門站集合」。
2. 約幾秒到十幾秒後應收到確認卡片。核對日期時間地點，按「加入日曆」。
3. 收到「✅ 已加入日曆」和連結後，打開 Google 測試日曆確認有這一筆。

成功後就可以開始 [FM-06 驗收](ACCEPTANCE.md#fm-06--手機端到端驗收)。驗收時第一個視窗會印出 `timing kind=text ...` 這類紀錄，表格需要的數字就從這裡抄，紀錄裡不含訊息原文或使用者 ID。

## 疑難排解

| 狀況 | 先檢查 |
| --- | --- |
| 傳訊息完全沒回應 | 兩個視窗是否都還開著；Webhook URL 是否為目前的通道網址加 `/callback`；Use webhook 是否開啟；第一個視窗有沒有出現新紀錄 |
| 收到官方帳號的罐頭回覆 | 第 1 步的「自動回應訊息」沒關 |
| 一直收到「只開放測試帳號」 | `ALLOWED_LINE_USER_IDS` 是否填對、存檔後是否重啟服務 |
| 收到「暫時無法辨識」 | Claude 金鑰是否填好、Console 是否還有額度 |
| 按「加入日曆」後說寫入失敗 | `token.json` 是否過期（重跑授權）；`GOOGLE_CALENDAR_ID` 是否正確；授權的帳號是否擁有這個日曆 |
| 活動跑到主要日曆 | `GOOGLE_CALENDAR_ID` 仍是 `primary` 或留空 |
| Webhook Verify 失敗 | 服務與通道是否開著，網址結尾是否有 `/callback` |

## 驗收結束後

- 兩個視窗按 `Ctrl+C` 關閉服務和通道。通道一關，網址就失效。
- 不再測試時，可以在 LINE Official Account Manager 停用 Webhook。
- 測試日曆可以保留給下次用，或在 Google 日曆設定中刪除。
- 專案根目錄的 `flowmind.db` 存有轉傳原文和 LINE 使用者 ID，不需要時可刪除（Git 已略過）。
- **金鑰外流時**：LINE 在 Developers Console 重新發行 Channel secret 與 access token；Google 在 Cloud Console 刪除 OAuth 用戶端並移除 `token.json`，再到 [Google 帳戶權限](https://myaccount.google.com/permissions) 撤銷存取；Claude 在 Console 刪除該金鑰。
