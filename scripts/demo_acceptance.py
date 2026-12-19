"""Offline walk-through of FM-02, FM-03 and FM-04 for owner acceptance.

Sends LINE webhook events through the real FastAPI app and prints what the bot would
reply. Buttons are pressed by sending the postback data the card itself carries.
Google writes go through the real GoogleCalendar client (fixed event id, draft marker,
409 read-back); only the Google API service under it is fake. Claude is replaced by
queued results, so nothing here measures recognition accuracy (that is FM-05).

Free and offline: no account, no .env, no network, and the database lives in a temporary
folder that is deleted afterwards.

    .\\.venv\\Scripts\\python.exe -B scripts\\demo_acceptance.py
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import itertools
import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import httplib2  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from googleapiclient.errors import HttpError  # noqa: E402

from flowmind.app import (MSG_CALENDAR_CONFLICT, MSG_CALENDAR_UNKNOWN,  # noqa: E402
                          create_app)
from flowmind.calendar_client import DRAFT_PROPERTY, GoogleCalendar, event_id_for  # noqa: E402
from flowmind.cards import CONFIDENCE_NOTE, END_ADJUSTED_NOTE  # noqa: E402
from flowmind.extractor import ExtractResult  # noqa: E402
from flowmind.models import TAIPEI, EventDraft, ExtractionOutput  # noqa: E402
from flowmind.store import DraftStore  # noqa: E402

SECRET = "demo-secret"
A, B, STRANGER = "U_甲", "U_乙", "U_陌生人"
TARGET_CALENDAR = "test-calendar"
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI)  # same fixed time as the eval
NOT_FOUND = "找不到這筆行程，請重新轉傳訊息。"


# ---- fakes ---------------------------------------------------------------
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
        self.replies: list[tuple[str, list[dict]]] = []

    def reply(self, token, messages):
        self.replies.append((token, messages))


class _Call:
    def __init__(self, run):
        self.run = run

    def execute(self):
        return self.run()


class FakeGoogleEvents:
    """Stand-in for the Calendar API `events()` resource, keyed by (calendar, event id).

    insert answers 409 whenever the id is already stored. The demo keeps deleted events as
    status "cancelled" so that their id still conflicts; how long Google keeps a deleted id is
    not guaranteed and is checked on the real calendar in FM-06.
    mode "fail" raises 503 before writing; "lose_response" writes, then the reply is lost.
    """

    def __init__(self):
        self.store: dict[tuple[str, str], dict] = {}
        self.mode = "ok"
        self.insert_calls: list[tuple[str, str]] = []
        self.get_calls: list[tuple[str, str]] = []

    def insert(self, calendarId, body):
        def run():
            key = (calendarId, body["id"])
            self.insert_calls.append(key)
            if self.mode == "fail":
                raise HttpError(httplib2.Response({"status": 503}), b"{}")
            if key in self.store:
                raise HttpError(httplib2.Response({"status": 409}), b"{}")
            event = copy.deepcopy(body)
            event.update(status="confirmed", htmlLink=f"https://calendar.google.com/event?eid={body['id']}")
            self.store[key] = event
            if self.mode == "lose_response":
                raise TimeoutError("written, but the response never arrived")
            return copy.deepcopy(event)
        return _Call(run)

    def get(self, calendarId, eventId):
        def run():
            self.get_calls.append((calendarId, eventId))
            if (calendarId, eventId) not in self.store:
                raise HttpError(httplib2.Response({"status": 404}), b"{}")
            return copy.deepcopy(self.store[(calendarId, eventId)])
        return _Call(run)

    def active_for(self, draft_id: str) -> list[dict]:
        """Visible events on the target calendar that carry this draft's marker."""
        return [e for (cal, _), e in self.store.items()
                if cal == TARGET_CALENDAR and e.get("status") != "cancelled"
                and e["extendedProperties"]["private"].get(DRAFT_PROPERTY) == draft_id]


def out(title, start, end="", all_day=False, location="", confidence="high"):
    return ExtractionOutput(is_event=True, title=title, start=start, end=end, all_day=all_day,
                            location=location, confidence=confidence, reason="")


# ---- driver --------------------------------------------------------------
class Demo:
    def __init__(self, db_dir: Path):
        self.ext, self.line, self.google = FakeExtractor(), FakeLine(), FakeGoogleEvents()
        calendar = GoogleCalendar("never-read-token.json", TARGET_CALENDAR)
        service = type("Service", (), {"events": lambda _self: self.google})()
        calendar._service = lambda: service  # the real insert() runs on the fake API
        self.store = DraftStore(str(db_dir / "demo.db"))
        app = create_app(channel_secret=SECRET, allowed_user_ids=frozenset({A, B}),
                         extractor=self.ext, line=self.line, calendar=calendar,
                         store=self.store, clock=lambda: NOW)
        self.client = TestClient(app)
        self.tokens = (f"reply-{n}" for n in itertools.count(1))
        self.passed = self.failed = 0
        self.status: int | None = None
        self.replied: list[list[dict]] = []

    def _post(self, event, secret=SECRET, status=200, replies=1):
        token = next(self.tokens)
        event["replyToken"] = token
        body = json.dumps({"events": [event]}).encode()
        sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
        before = len(self.line.replies)
        self.status = self.client.post("/callback", content=body,
                                       headers={"x-line-signature": sig}).status_code
        new = self.line.replies[before:]
        if any(t != token for t, _ in new):
            raise AssertionError("a reply used another event's reply token")
        self.replied = [messages for _, messages in new]
        self._show()
        if (self.status, len(self.replied)) != (status, replies) or any(len(m) != 1 for m in self.replied):
            self.check(False, f"預期 HTTP {status}、回覆 {replies} 次且每次一則訊息，"
                              f"實際 HTTP {self.status}、回覆 {len(self.replied)} 次，"
                              f"每次訊息數 {[len(m) for m in self.replied]}")
        return self.replied[0] if len(self.replied) == 1 else None

    def say(self, user, text, source_type="user", secret=SECRET, status=200, replies=1):
        print(f"  {user} 傳訊息：「{text}」")
        source = {"type": source_type, "userId": user}
        if source_type == "group":
            source["groupId"] = "C_group"
        return self._post({"type": "message", "source": source,
                           "message": {"type": "text", "id": "1", "text": text}}, secret, status, replies)

    def press(self, user, card_reply, label):
        """Press the button whose visible label the user sees, sending exactly its data."""
        action = button(card_reply, label)["action"]
        print(f"  {user} 按「{action['label']}」")
        return self._post({"type": "postback", "source": {"type": "user", "userId": user},
                           "postback": {"data": action["data"]}})

    def _show(self):
        if self.status != 200:
            print(f"    → 伺服器回應 HTTP {self.status}，機器人沒有回覆")
        elif not self.replied:
            print("    → 機器人沒有回覆")
        for reply in self.replied:
            for message in reply:
                for line in render(message).splitlines():
                    print(f"    │ {line}")

    def check(self, ok: bool, what: str):
        self.passed += bool(ok)
        self.failed += not ok
        print(f"  {'✅' if ok else '❌'} {what}")

    def one_reply(self) -> bool:
        return self.status == 200 and len(self.replied) == 1

    def active(self, draft_id) -> int:
        return len(self.google.active_for(draft_id))

    def state(self, draft_id, status, active, written=None) -> bool:
        """Stored status, visible events, and (when given) whether the draft is marked written."""
        stored = self.store.get(draft_id)
        ok = stored.status == status and self.active(draft_id) == active
        if written is not None:
            ok = ok and stored.calendar_written == written
            ok = ok and stored.calendar_link == (link_for(draft_id) if written else "")
        return ok

    def calls(self):
        return list(self.google.insert_calls), list(self.google.get_calls)

    def inserts_for(self, draft_id) -> int:
        return self.google.insert_calls.count((TARGET_CALENDAR, event_id_for(draft_id)))


# ---- reading replies -----------------------------------------------------
def render(message: dict) -> str:
    if message["type"] == "text":
        return message["text"]
    contents = message["contents"]
    lines = ["┌ 確認卡片"] + [f"│ {c['text']}" for c in contents["body"]["contents"]]
    buttons = "  ".join(f"[{b['action']['label']}]" for b in contents["footer"]["contents"])
    return "\n".join(lines + [f"└ {buttons}"])


def text_of(reply) -> str:
    return render(reply[0]) if reply else ""


def is_card(reply) -> bool:
    return bool(reply) and reply[0]["type"] == "flex"


LABELS = {"加入日曆": "✅ 加入日曆", "忽略": "❌ 忽略"}


def button(reply, name) -> dict:
    return next(b for b in reply[0]["contents"]["footer"]["contents"]
                if b["action"]["label"] == LABELS[name])


def draft_id_of(reply) -> str:
    """The draft both buttons point at; raises if the buttons disagree or are malformed."""
    datas = [dict(p.split("=", 1) for p in b["action"]["data"].split("&"))
             for b in reply[0]["contents"]["footer"]["contents"]]
    ids = {d["id"] for d in datas}
    if len(ids) != 1:
        raise AssertionError("buttons point at different drafts")
    return ids.pop()


def card_buttons_ok(reply) -> bool:
    """Exactly two buttons; what each one shows matches what it sends."""
    draft = draft_id_of(reply)
    buttons = reply[0]["contents"]["footer"]["contents"]
    if len(buttons) != 2 or any(b.get("type") != "button" for b in buttons):
        return False
    actions = [b["action"] for b in buttons]
    expected = [
        {"type": "postback", "label": "✅ 加入日曆", "displayText": "加入日曆", "data": f"action=confirm&id={draft}"},
        {"type": "postback", "label": "❌ 忽略", "displayText": "忽略", "data": f"action=ignore&id={draft}"},
    ]
    return actions == expected


def link_for(draft_id) -> str:
    return f"https://calendar.google.com/event?eid={event_id_for(draft_id)}"


def added_text(title, when, draft_id) -> str:
    """The full success reply, including the link of this draft's own event."""
    return f"✅ 已加入日曆：{title}\n🕐 {when}\n{link_for(draft_id)}"


def when_line(reply) -> str:
    """The card's time line, without the clock emoji."""
    body = reply[0]["contents"]["body"]["contents"]
    return next(c["text"] for c in body if c["text"].startswith("🕐 "))[2:]


def notes(reply) -> list[str]:
    body = reply[0]["contents"]["body"]["contents"]
    return [c["text"] for c in body if c["text"].startswith("⚠️")]


def section(title):
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def scene(title):
    print(f"\n▶ {title}")


# ---- scenarios -----------------------------------------------------------
def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        d = Demo(Path(tmp))
        g = d.google

        section("FM-04 · Google 日曆失敗與重試（F05、F06）")

        scene("1. 寫入前 Google 故障，提示先查看日曆，重按後成功")
        d.ext.next = out("牙醫回診", "2026-12-18T15:00")
        card = d.say(A, "週五下午三點牙醫回診")
        draft = draft_id_of(card)
        d.check(is_card(card) and card_buttons_ok(card), "卡片的兩個按鈕都指向這份草稿，動作正確")
        g.mode = "fail"
        r = d.press(A, card, "加入日曆")
        g.mode = "ok"
        d.check(d.one_reply() and text_of(r) == MSG_CALENDAR_UNKNOWN
                and d.state(draft, "pending", 0, written=False),
                "故障時沒有活動、沒有回報成功，提示先查看日曆，草稿可再按")
        r = d.press(A, card, "加入日曆")
        d.check(d.one_reply() and text_of(r) == added_text("牙醫回診", "12/18（五） 15:00–16:00", draft)
                and d.inserts_for(draft) == 2 and d.state(draft, "confirmed", 1, written=True),
                "重按時再次寫入同一個活動 ID，成功加入 1 筆，回覆附上這筆活動的連結")

        scene("2. 已寫進日曆但回應逾時，重按後核對是同一份草稿，仍只有 1 筆")
        d.ext.next = out("部門會議", "2026-12-21T09:30", location="3F 會議室")
        card = d.say(A, "下週一早上九點半部門會議，3F 會議室")
        draft = draft_id_of(card)
        g.mode = "lose_response"
        r = d.press(A, card, "加入日曆")
        g.mode = "ok"
        d.check(d.one_reply() and text_of(r) == MSG_CALENDAR_UNKNOWN
                and d.state(draft, "pending", 1, written=False),
                "其實已寫入 1 筆，但結果不明，所以不回報成功，提示先查看日曆，草稿可再按")
        gets = len(g.get_calls)
        r = d.press(A, card, "加入日曆")
        d.check(d.one_reply() and text_of(r) == added_text("部門會議", "12/21（一） 09:30–10:30", draft)
                and d.inserts_for(draft) == 2 and d.state(draft, "confirmed", 1, written=True)
                and g.get_calls[gets:] == [(TARGET_CALENDAR, event_id_for(draft))],
                "重按收到「ID 已存在」後，到目標日曆讀回並確認草稿標記，仍只有 1 筆")

        scene("3. 結果不明後，使用者已在日曆刪掉那筆活動，再按也不重新新增")
        d.ext.next = out("繳房租", "2026-12-25", all_day=True)
        card = d.say(A, "25 號要繳房租")
        draft = draft_id_of(card)
        g.mode = "lose_response"
        r1 = d.press(A, card, "加入日曆")
        g.mode = "ok"
        first_ok = text_of(r1) == MSG_CALENDAR_UNKNOWN and d.state(draft, "pending", 1, written=False)
        g.store[(TARGET_CALENDAR, event_id_for(draft))]["status"] = "cancelled"  # deleted in Google
        r = d.press(A, card, "加入日曆")
        d.check(first_ok and d.one_reply() and text_of(r) == MSG_CALENDAR_CONFLICT
                and d.state(draft, "pending", 0, written=False),
                "沒有重新新增，提示已被刪除或無法核對、請到日曆確認")

        scene("4. 活動 ID 被不屬於這份草稿的活動占用時，不回報成功")
        d.ext.next = out("健身", "2026-12-17T07:00")
        card = d.say(A, "明天早上七點健身")
        draft = draft_id_of(card)
        g.store[(TARGET_CALENDAR, event_id_for(draft))] = {
            "id": event_id_for(draft), "status": "confirmed", "summary": "別人的活動",
            "extendedProperties": {"private": {DRAFT_PROPERTY: "another-draft"}}}
        r = d.press(A, card, "加入日曆")
        d.check(d.one_reply() and text_of(r) == MSG_CALENDAR_CONFLICT
                and d.state(draft, "pending", 0, written=False)
                and g.store[(TARGET_CALENDAR, event_id_for(draft))]["summary"] == "別人的活動",
                "讀回的活動標記不符，不把別人的活動當成這筆，也不改動它")

        scene("5. 連按兩次加入日曆")
        d.ext.next = out("聚餐", "2026-12-23T19:00", location="公館")
        card = d.say(A, "下禮拜三晚上七點公館聚餐")
        draft = draft_id_of(card)
        r1 = d.press(A, card, "加入日曆")
        first_ok = (text_of(r1) == added_text("聚餐", "12/23（三） 19:00–20:00", draft)
                    and d.state(draft, "confirmed", 1, written=True) and d.inserts_for(draft) == 1)
        r = d.press(A, card, "加入日曆")
        d.check(first_ok and d.one_reply() and text_of(r) == "這筆行程已經加入日曆了。"
                and d.inserts_for(draft) == 1 and d.state(draft, "confirmed", 1, written=True),
                "第一次成功加入，第二次回覆已經加入，只寫入 1 次")

        section("FM-02 · LINE 來源與權限（F01、F04）")

        scene("6. 甲、乙都在白名單內，乙不能確認或忽略甲的草稿")
        d.ext.next = out("讀書會", "2026-12-20T14:00")
        card = d.say(A, "週日下午兩點讀書會")
        draft = draft_id_of(card)
        results, before = [], d.calls()
        for label in ("加入日曆", "忽略"):
            r = d.press(B, card, label)
            stored = d.store.get(draft)
            results.append(d.one_reply() and text_of(r) == NOT_FOUND and stored.user_id == A
                           and d.state(draft, "pending", 0, written=False))
        d.check(all(results) and d.calls() == before,
                "乙每次都只收到「找不到這筆行程」，草稿仍屬於甲且待確認，日曆沒被呼叫")
        r = d.press(A, card, "加入日曆")
        d.check(d.one_reply() and text_of(r) == added_text("讀書會", "12/20（日） 14:00–15:00", draft)
                and d.state(draft, "confirmed", 1, written=True),
                "甲仍然可以加入")
        d.ext.next = out("聚會", "2026-12-28T18:00")
        card = d.say(A, "28 號晚上六點聚會")
        draft = draft_id_of(card)
        before = d.calls()
        r = d.press(A, card, "忽略")
        d.check(d.one_reply() and text_of(r) == "已忽略這筆行程。" and d.state(draft, "ignored", 0, written=False)
                and d.calls() == before,
                "甲也可以忽略自己的草稿")

        calls = d.ext.calls
        scene("7. 簽章錯誤的請求（不是 LINE 送來的）")
        d.say(A, "明天開會", secret="wrong-secret", status=400, replies=0)
        bad_sig = d.status == 400 and not d.replied
        scene("8. 群組裡的訊息")
        d.say(A, "明天開會", source_type="group", replies=0)
        group = d.status == 200 and not d.replied
        scene("9. 不在白名單的陌生人")
        r = d.say(STRANGER, "明天開會")
        stranger = d.one_reply() and text_of(r).startswith("這個助理目前只開放測試帳號。")
        d.check(bad_sig and group and stranger,
                "簽章錯誤回 HTTP 400；群組不回覆；陌生人只收到一則測試帳號提示")
        d.check(d.ext.calls == calls, "以上三種情況都沒有呼叫 AI 辨識（不產生費用）")

        section("FM-03 · 草稿卡片與改期（F03、F07）")

        scene("10. 全天行程")
        d.ext.next = out("員工旅遊", "2026-12-26", all_day=True)
        r = d.say(A, "26 號員工旅遊")
        d.check(when_line(r) == "12/26（六） 全天", "時間欄為「12/26（六） 全天」")

        scene("11. 跨年的多日行程")
        d.ext.next = out("跨年連假", "2026-12-31", end="2027-01-01", all_day=True)
        r = d.say(A, "12/31 到 1/1 跨年連假")
        d.check(when_line(r) == "12/31（四） – 2027/1/1（五） 全天", "時間欄為「12/31（四） – 2027/1/1（五） 全天」")

        scene("12. 跨午夜的行程")
        d.ext.next = out("夜班", "2026-12-18T22:00", end="2026-12-19T02:00")
        r = d.say(A, "週五晚上十點到凌晨兩點夜班")
        d.check(when_line(r) == "12/18（五） 22:00 – 12/19（六） 02:00", "時間欄同時寫出起訖兩天")

        scene("13. 結束時間早於或等於開始時間")
        ok = []
        for text, end in (("明天四點面試，三點結束", "2026-12-17T15:00"), ("明天四點面試，四點結束", "2026-12-17T16:00")):
            d.ext.next = out("面試", "2026-12-17T16:00", end=end)
            r = d.say(A, text)
            stored = d.store.get(draft_id_of(r)).draft
            length = datetime.fromisoformat(stored.end) - datetime.fromisoformat(stored.start)
            ok.append(when_line(r) == "12/17（四） 16:00–17:00" and notes(r) == [END_ADJUSTED_NOTE]
                      and length == timedelta(hours=1))
        d.check(all(ok), "兩種情況都改成一小時（16:00–17:00），存下的草稿也是一小時，並提示確認")

        scene("14. 中、低信心的提示")
        d.ext.next = out("看電影", "2026-12-19T19:00", confidence="medium")
        r1 = d.say(A, "週六晚上大概七點看電影吧")
        d.ext.next = out("同學會", "2026-12-27T18:00", confidence="low")
        r2 = d.say(A, "好像是月底那個週日晚上同學會？")
        d.ext.next = out("午餐", "2026-12-17T12:00", confidence="high")
        r3 = d.say(A, "明天中午吃飯")
        d.check(notes(r1) == [CONFIDENCE_NOTE["medium"]] and notes(r2) == [CONFIDENCE_NOTE["low"]]
                and notes(r3) == [], "中、低信心各只出現自己的提示，高信心沒有提示")

        scene("15. 改期：傳新訊息建立新草稿，原本的活動完全不變")
        d.ext.next = out("客戶簡報", "2026-12-22T10:00", location="A 公司")
        card = d.say(A, "週二早上十點在 A 公司客戶簡報")
        first = draft_id_of(card)
        r = d.press(A, card, "加入日曆")
        original = g.store.get((TARGET_CALENDAR, event_id_for(first)), {})
        d.check(text_of(r) == added_text("客戶簡報", "12/22（二） 10:00–11:00", first)
                and d.state(first, "confirmed", 1, written=True) and d.inserts_for(first) == 1
                and original.get("summary") == "客戶簡報" and original.get("location") == "A 公司"
                and original["start"]["dateTime"] == "2026-12-22T10:00:00+08:00"
                and original["end"]["dateTime"] == "2026-12-22T11:00:00+08:00",
                "改期前：原本週二 10:00–11:00 在 A 公司的活動確實已在日曆上")
        snapshot, calls = copy.deepcopy(g.store), d.calls()
        d.ext.next = out("客戶簡報", "2026-12-24T14:00", location="A 公司")
        card = d.say(A, "客戶簡報改到週四下午兩點")
        second = draft_id_of(card)
        new = d.store.get(second)
        d.check(second != first and new.status == "pending" and new.draft.start == "2026-12-24T14:00:00+08:00"
                and when_line(card) == "12/24（四） 14:00–15:00",
                "改期產生新的待確認草稿，時間是週四 14:00")
        d.check(g.store == snapshot and d.calls() == calls and d.state(first, "confirmed", 1, written=True),
                "日曆內容與改期前完全相同、沒有任何讀寫，原草稿仍是已加入")

        print(f"\n共 {d.passed + d.failed} 項檢查：{d.passed} 項符合，{d.failed} 項不符合。")
        return 1 if d.failed else 0


if __name__ == "__main__":
    sys.exit(main())
