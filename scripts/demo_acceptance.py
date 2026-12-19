"""Offline walk-through of FM-02, FM-03 and FM-04 for owner acceptance.

Sends signed LINE webhook events through the real FastAPI app and prints what the bot
would reply. Claude, LINE and Google are replaced by fakes, so it is free, needs no
account and never touches .env, a real calendar or the network.

    .\\.venv\\Scripts\\python.exe scripts\\demo_acceptance.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from flowmind.app import create_app  # noqa: E402
from flowmind.calendar_client import CalendarConflict  # noqa: E402
from flowmind.extractor import ExtractResult  # noqa: E402
from flowmind.models import TAIPEI, EventDraft, ExtractionOutput  # noqa: E402
from flowmind.store import DraftStore  # noqa: E402

SECRET = "demo-secret"
A, B, STRANGER = "U_甲", "U_乙", "U_陌生人"
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI)  # same fixed time as the eval


class FakeExtractor:
    """Returns whatever the scenario queued, as Claude would after reading the message."""

    def __init__(self):
        self.next: ExtractionOutput | None = None
        self.calls = 0

    def extract(self, text, now):
        self.calls += 1
        out, self.next = self.next, None
        if out is None:
            return ExtractResult(None, "閒聊")
        return ExtractResult(EventDraft.from_output(out, text), "ok")


class FakeLine:
    def __init__(self):
        self.replies: list[list[dict]] = []

    def reply(self, token, messages):
        self.replies.append(messages)


class FakeCalendar:
    """One event per draft id, like the real Google client with its fixed event id."""

    def __init__(self):
        self.events: dict[str, EventDraft] = {}
        self.mode = "ok"  # ok | fail | lose_response | conflict

    def insert(self, draft, draft_id):
        if self.mode == "fail":
            raise RuntimeError("Google 暫時故障（寫入前）")
        if self.mode == "conflict":
            raise CalendarConflict("活動已被刪除")
        self.events.setdefault(draft_id, draft)
        if self.mode == "lose_response":
            raise TimeoutError("已寫入，但回應沒有傳回來")
        return f"https://calendar.google.com/event?eid={draft_id}"


def out(title, start, end="", all_day=False, location="", confidence="high"):
    return ExtractionOutput(is_event=True, title=title, start=start, end=end, all_day=all_day,
                            location=location, confidence=confidence, reason="")


class Demo:
    def __init__(self, db_dir: Path):
        self.ext, self.line, self.cal = FakeExtractor(), FakeLine(), FakeCalendar()
        app = create_app(channel_secret=SECRET, allowed_user_ids=frozenset({A, B}),
                         extractor=self.ext, line=self.line, calendar=self.cal,
                         store=DraftStore(str(db_dir / "demo.db")), clock=lambda: NOW)
        self.client = TestClient(app)
        self.passed = self.failed = 0

    # ---- sending ------------------------------------------------------
    def _post(self, event, secret=SECRET):
        body = json.dumps({"events": [event]}).encode()
        sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
        before = len(self.line.replies)
        status = self.client.post("/callback", content=body, headers={"x-line-signature": sig}).status_code
        new = self.line.replies[before:]
        return status, (new[-1] if new else None)

    def say(self, user, text, source_type="user", secret=SECRET):
        print(f"  {user} 傳訊息：「{text}」")
        source = {"type": source_type, "userId": user}
        if source_type == "group":
            source["groupId"] = "C_group"
        status, reply = self._post({"type": "message", "replyToken": "r", "source": source,
                                    "message": {"type": "text", "id": "1", "text": text}}, secret)
        self._show(status, reply)
        return reply

    def press(self, user, action, draft_id):
        label = {"confirm": "加入日曆", "ignore": "忽略"}[action]
        print(f"  {user} 按「{label}」")
        status, reply = self._post({"type": "postback", "replyToken": "r",
                                    "source": {"type": "user", "userId": user},
                                    "postback": {"data": f"action={action}&id={draft_id}"}})
        self._show(status, reply)
        return reply

    def _show(self, status, reply):
        if status != 200:
            print(f"    → 伺服器回應 HTTP {status}，機器人沒有回覆")
        elif reply is None:
            print("    → 機器人沒有回覆")
        else:
            for message in reply:
                for line in render(message).splitlines():
                    print(f"    │ {line}")

    # ---- checking -----------------------------------------------------
    def check(self, ok: bool, what: str):
        mark = "✅" if ok else "❌"
        self.passed += ok
        self.failed += not ok
        print(f"  {mark} {what}")

    def events_for(self, draft_id):
        return 1 if draft_id in self.cal.events else 0


def render(message: dict) -> str:
    if message["type"] == "text":
        return message["text"]
    contents = message["contents"]
    lines = ["┌ 確認卡片"] + [f"│ {c['text']}" for c in contents["body"]["contents"]]
    buttons = "  ".join(f"[{b['action']['label']}]" for b in contents["footer"]["contents"])
    return "\n".join(lines + [f"└ {buttons}"])


def draft_id_of(reply) -> str:
    card = reply[0]
    return card["contents"]["footer"]["contents"][0]["action"]["data"].split("id=")[1]


def card_text(reply) -> str:
    return render(reply[0]) if reply else ""


def section(title):
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def scene(title):
    print(f"\n▶ {title}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        d = Demo(Path(tmp))
        cal = d.cal

        section("FM-04 · Google 日曆失敗與重試（F05、F06）")

        scene("1. 寫入前 Google 故障，之後重按可以成功")
        d.ext.next = out("牙醫回診", "2026-12-18T15:00")
        draft = draft_id_of(d.say(A, "週五下午三點牙醫回診"))
        cal.mode = "fail"
        d.press(A, "confirm", draft)
        d.check(d.events_for(draft) == 0, "故障時日曆沒有任何活動")
        cal.mode = "ok"
        r = d.press(A, "confirm", draft)
        d.check(d.events_for(draft) == 1 and "已加入日曆" in card_text(r), "重按後成功加入 1 筆")

        scene("2. 已寫進日曆但回應逾時，重按後仍只有 1 筆")
        d.ext.next = out("部門會議", "2026-12-21T09:30", location="3F 會議室")
        draft = draft_id_of(d.say(A, "下週一早上九點半部門會議，3F 會議室"))
        cal.mode = "lose_response"
        d.press(A, "confirm", draft)
        cal.mode = "ok"
        r = d.press(A, "confirm", draft)
        d.check(d.events_for(draft) == 1, "日曆上同一份草稿只有 1 筆活動")
        d.check("已加入日曆" in card_text(r), "重按後回報成功")

        scene("3. 對應的日曆活動已被刪除或屬於別的草稿時，不重複新增")
        d.ext.next = out("繳房租", "2026-12-25", all_day=True)
        draft = draft_id_of(d.say(A, "25 號要繳房租"))
        cal.mode = "conflict"
        r = d.press(A, "confirm", draft)
        cal.mode = "ok"
        d.check(d.events_for(draft) == 0 and "沒有再次新增" in card_text(r), "沒有新增活動，並提示先核對日曆")

        scene("4. 連按兩次加入日曆")
        d.ext.next = out("聚餐", "2026-12-23T19:00", location="公館")
        draft = draft_id_of(d.say(A, "下禮拜三晚上七點公館聚餐"))
        d.press(A, "confirm", draft)
        r = d.press(A, "confirm", draft)
        d.check(d.events_for(draft) == 1 and "已經加入日曆了" in card_text(r), "只有 1 筆，第二次提示已加入")

        section("FM-02 · LINE 來源與權限（F01、F04）")

        scene("5. 甲、乙都在白名單內，乙不能操作甲的草稿")
        d.ext.next = out("讀書會", "2026-12-20T14:00")
        draft = draft_id_of(d.say(A, "週日下午兩點讀書會"))
        d.press(B, "confirm", draft)
        d.press(B, "ignore", draft)
        d.check(d.events_for(draft) == 0, "乙按加入或忽略都沒有效果")
        r = d.press(A, "confirm", draft)
        d.check(d.events_for(draft) == 1, "甲仍然可以加入")

        calls = d.ext.calls
        scene("6. 簽章錯誤的請求（不是 LINE 送來的）")
        d.say(A, "明天開會", secret="wrong-secret")
        scene("7. 群組裡的訊息")
        d.say(A, "明天開會", source_type="group")
        scene("8. 不在白名單的陌生人")
        r = d.say(STRANGER, "明天開會")
        d.check(d.ext.calls == calls, "以上三種情況都沒有呼叫 AI 辨識（不產生費用）")
        d.check(r is not None and "只開放測試帳號" in card_text(r), "陌生人只收到測試帳號提示")

        section("FM-03 · 草稿卡片與改期（F03、F07）")

        scene("9. 全天行程")
        d.ext.next = out("員工旅遊", "2026-12-26", all_day=True)
        r = d.say(A, "26 號員工旅遊")
        d.check("全天" in card_text(r), "卡片顯示全天")

        scene("10. 跨年的多日行程")
        d.ext.next = out("跨年連假", "2026-12-31", end="2027-01-01", all_day=True)
        r = d.say(A, "12/31 到 1/1 跨年連假")
        d.check("12/31" in card_text(r) and "2027/1/1" in card_text(r), "卡片顯示起始日和明年的結束日")

        scene("11. 跨午夜的行程")
        d.ext.next = out("夜班", "2026-12-18T22:00", end="2026-12-19T02:00")
        r = d.say(A, "週五晚上十點到凌晨兩點夜班")
        d.check("12/18" in card_text(r) and "12/19" in card_text(r), "卡片同時顯示起訖兩天")

        scene("12. 結束時間不晚於開始時間")
        d.ext.next = out("面試", "2026-12-17T16:00", end="2026-12-17T15:00")
        r = d.say(A, "明天四點面試，三點結束")
        d.check("已先改成一小時" in card_text(r), "卡片提示已先改成一小時")

        scene("13. 中、低信心的提示")
        d.ext.next = out("看電影", "2026-12-19T19:00", confidence="medium")
        r1 = d.say(A, "週六晚上大概七點看電影吧")
        d.ext.next = out("同學會", "2026-12-27T18:00", confidence="low")
        r2 = d.say(A, "好像是月底那個週日晚上同學會？")
        d.check("有些不確定" in card_text(r1) and "很不確定" in card_text(r2), "中、低信心各有不同提示")

        scene("14. 改期：傳新訊息建立新草稿，原本的活動不變")
        d.ext.next = out("客戶簡報", "2026-12-22T10:00")
        first = draft_id_of(d.say(A, "週二早上十點客戶簡報"))
        d.press(A, "confirm", first)
        d.ext.next = out("客戶簡報", "2026-12-24T14:00")
        second = draft_id_of(d.say(A, "客戶簡報改到週四下午兩點"))
        d.check(first != second and d.events_for(second) == 0, "改期產生新的草稿卡片，尚未寫入")
        d.check(cal.events[first].start.startswith("2026-12-22T10:00"), "原本週二的活動沒有被改動")

        print(f"\n共 {d.passed + d.failed} 項檢查：{d.passed} 項符合，{d.failed} 項不符合。")
        return 1 if d.failed else 0


if __name__ == "__main__":
    sys.exit(main())
