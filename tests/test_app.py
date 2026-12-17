import base64
import hashlib
import hmac
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from flowmind.app import (MSG_CALENDAR_CONFLICT, MSG_CALENDAR_UNKNOWN, MSG_ERROR, MSG_NO_EVENT,
                          create_app)
from flowmind.calendar_client import CalendarConflict
from flowmind.extractor import ClaudeExtractor, ExtractResult
from flowmind.models import TAIPEI, EventDraft, ExtractionOutput
from flowmind.store import DraftStore

SECRET = "test-secret"
USER = "U_owner"
OTHER = "U_friend"  # also on the allow-list


class FakeExtractor:
    def __init__(self):
        self.next = None
        self.error = False
        self.calls = 0

    def extract(self, text, now):
        self.calls += 1
        if self.error:
            raise RuntimeError("boom")
        if self.next is None:
            return ExtractResult(None, "閒聊")
        return ExtractResult(EventDraft.from_output(self.next, text), "ok")


class FakeLine:
    def __init__(self):
        self.replies = []

    def reply(self, token, messages):
        self.replies.append((token, messages))


class FakeCalendar:
    """Behaves like GoogleCalendar: one event per draft id, however often insert is called."""

    def __init__(self):
        self.events = {}  # draft_id -> draft
        self.calls = 0
        self.fail = False  # fails before anything is written
        self.lose_response = False  # writes the event, then the response never arrives
        self.conflict = False  # the event id is taken by a deleted or foreign event

    @property
    def inserted(self):
        return list(self.events.values())

    def insert(self, draft, draft_id):
        self.calls += 1
        if self.fail:
            raise RuntimeError("google down")
        if self.conflict:
            raise CalendarConflict("deleted")
        self.events.setdefault(draft_id, draft)
        if self.lose_response:
            raise TimeoutError("response lost")
        return f"https://calendar.google.com/event?eid={draft_id}"


class SpyStore(DraftStore):
    def __init__(self, path):
        super().__init__(path)
        self.created = []

    def create(self, user_id, draft):
        self.created.append(draft)
        return super().create(user_id, draft)


def make_app(tmp_path, extractor, allowed=frozenset({USER})):
    line, cal = FakeLine(), FakeCalendar()
    store = SpyStore(str(tmp_path / "app.db"))
    app = create_app(channel_secret=SECRET, allowed_user_ids=allowed, extractor=extractor,
                     line=line, calendar=cal, store=store,
                     clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI))
    return TestClient(app), line, cal, store


def make_app_two_users(tmp_path, extractor=None):
    client, line, cal, store = make_app(tmp_path, extractor or FakeExtractor(),
                                        allowed=frozenset({USER, OTHER}))
    return client, line, cal, store


@pytest.fixture
def env(tmp_path):
    ext = FakeExtractor()
    client, line, cal, store = make_app(tmp_path, ext)
    return client, ext, line, cal, store


def post(client, *events, secret=SECRET):
    body = json.dumps({"events": list(events)}).encode()
    sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return client.post("/callback", content=body, headers={"x-line-signature": sig})


def text_event(text, user=USER, token="r1"):
    return {"type": "message", "replyToken": token, "source": {"type": "user", "userId": user},
            "message": {"type": "text", "id": "1", "text": text}}


def postback(action, draft_id, token="r2", user=USER):
    return {"type": "postback", "replyToken": token, "source": {"type": "user", "userId": user},
            "postback": {"data": f"action={action}&id={draft_id}"}}


def event_output():
    return ExtractionOutput(is_event=True, title="聚餐", start="2026-12-23T19:00", end="",
                            all_day=False, location="公館", confidence="high", reason="")


def last_draft_id(line):
    card = line.replies[-1][1][0]
    return card["contents"]["footer"]["contents"][0]["action"]["data"].split("id=")[1]


def test_rejects_bad_signature(env):
    client, *_ = env
    assert post(client, text_event("hi"), secret="wrong").status_code == 400


def test_text_with_event_replies_card(env):
    client, ext, line, cal, store = env
    ext.next = event_output()
    assert post(client, text_event("下禮拜三晚上七點聚餐")).status_code == 200
    token, messages = line.replies[-1]
    assert token == "r1" and messages[0]["type"] == "flex"
    assert store.get(last_draft_id(line)).status == "pending"
    assert cal.inserted == []  # nothing written before confirmation


def fake_provider(stop_reason, parsed_output):
    response = SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed_output, stop_details=None)
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=lambda **kw: response)))


CHAT_OUTPUT = ExtractionOutput(is_event=False, title="", start="", end="", all_day=False,
                               location="", confidence="high", reason="refusal")


@pytest.mark.parametrize("stop_reason, parsed_output, expected", [
    ("refusal", None, MSG_ERROR),
    ("max_tokens", None, MSG_ERROR),
    ("end_turn", CHAT_OUTPUT, MSG_NO_EVENT),  # genuine chat, even with reason text "refusal"
], ids=["refusal", "max_tokens_no_output", "genuine_chat"])
def test_model_outcome_reply_without_draft_or_calendar(tmp_path, stop_reason, parsed_output, expected):
    extractor = ClaudeExtractor(client=fake_provider(stop_reason, parsed_output))
    client, line, cal, store = make_app(tmp_path, extractor)
    post(client, text_event("哈哈你今天好好笑喔"))
    assert [(m["type"], m.get("text")) for m in line.replies[-1][1]] == [("text", expected)]
    assert store.created == [] and cal.inserted == []


def test_text_without_event(env):
    client, _, line, *_ = env
    post(client, text_event("哈哈"))
    assert line.replies[-1][1][0]["text"] == MSG_NO_EVENT


def test_extractor_error_replies_politely(env):
    client, ext, line, *_ = env
    ext.error = True
    post(client, text_event("明天開會"))
    assert line.replies[-1][1][0]["text"] == MSG_ERROR


def test_confirm_inserts_once_even_if_clicked_twice(env):
    client, ext, line, cal, store = env
    ext.next = event_output()
    post(client, text_event("聚餐"))
    draft_id = last_draft_id(line)
    post(client, postback("confirm", draft_id))
    post(client, postback("confirm", draft_id, token="r3"))
    assert len(cal.inserted) == 1 and cal.calls == 1
    assert "已加入日曆" in line.replies[-2][1][0]["text"]
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"]
    assert store.get(draft_id).calendar_link.startswith("https://calendar.google.com")


def test_ignore_then_confirm_does_nothing(env):
    client, ext, line, cal, _ = env
    ext.next = event_output()
    post(client, text_event("聚餐"))
    draft_id = last_draft_id(line)
    post(client, postback("ignore", draft_id))
    post(client, postback("confirm", draft_id, token="r3"))
    assert cal.inserted == []
    assert "已經忽略" in line.replies[-1][1][0]["text"]


def test_calendar_failure_allows_retry(env):
    client, ext, line, cal, store = env
    ext.next = event_output()
    post(client, text_event("聚餐"))
    draft_id = last_draft_id(line)
    cal.fail = True
    post(client, postback("confirm", draft_id))
    assert "失敗" in line.replies[-1][1][0]["text"]
    assert store.get(draft_id).status == "pending"
    cal.fail = False
    post(client, postback("confirm", draft_id, token="r3"))
    assert len(cal.inserted) == 1
    assert "已加入日曆" in line.replies[-1][1][0]["text"]


def new_draft(client, ext, line):
    ext.next = event_output()
    post(client, text_event("聚餐"))
    return last_draft_id(line)


def test_written_but_response_lost_then_retry_keeps_one_event(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    cal.lose_response = True
    post(client, postback("confirm", draft_id))
    assert line.replies[-1][1][0]["text"] == MSG_CALENDAR_UNKNOWN  # tells user to check first
    assert store.get(draft_id).status == "pending" and len(cal.inserted) == 1
    cal.lose_response = False
    post(client, postback("confirm", draft_id, token="r3"))
    post(client, postback("confirm", draft_id, token="r4"))
    assert len(cal.inserted) == 1 and cal.calls == 2
    assert f"eid={draft_id}" in line.replies[-2][1][0]["text"]
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"]
    assert store.get(draft_id).status == "confirmed"


def test_confirm_resumes_attempt_interrupted_before_link_saved(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    store.transition(draft_id, USER, "pending", "confirmed")  # server died mid-insert
    post(client, postback("confirm", draft_id))
    post(client, postback("confirm", draft_id, token="r3"))
    assert len(cal.inserted) == 1 and cal.calls == 1
    assert "已加入日曆" in line.replies[-2][1][0]["text"]
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"]


def test_interrupted_draft_cannot_be_finished_by_another_user(tmp_path):
    client, line, cal, store = make_app_two_users(tmp_path)
    draft_id = store.create(USER, EventDraft.from_output(event_output(), "聚餐"))
    store.transition(draft_id, USER, "pending", "confirmed")
    post(client, postback("confirm", draft_id, user=OTHER))
    assert cal.calls == 0 and "找不到" in line.replies[-1][1][0]["text"]


def test_calendar_conflict_is_not_reported_as_success(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    cal.conflict = True
    post(client, postback("confirm", draft_id))
    assert line.replies[-1][1][0]["text"] == MSG_CALENDAR_CONFLICT
    assert cal.inserted == [] and store.get(draft_id).status == "pending"


def test_stranger_gets_user_id_and_no_extraction(env):
    client, ext, line, cal, _ = env
    ext.next = event_output()
    post(client, text_event("聚餐", user="U_stranger"))
    assert "U_stranger" in line.replies[-1][1][0]["text"]
    assert cal.inserted == []


def test_other_user_cannot_confirm_owner_draft(env):
    client, ext, line, cal, _ = env
    ext.next = event_output()
    post(client, text_event("聚餐"))
    draft_id = last_draft_id(line)
    post(client, postback("confirm", draft_id, user="U_stranger"))
    assert cal.inserted == []


def test_group_messages_ignored_in_v01(env):
    client, _, line, *_ = env
    ev = text_event("明天開會")
    ev["source"] = {"type": "group", "groupId": "G1", "userId": USER}
    post(client, ev)
    assert line.replies == []


def test_non_text_message(env):
    client, _, line, *_ = env
    ev = text_event("x")
    ev["message"] = {"type": "image", "id": "2"}
    post(client, ev)
    assert "文字" in line.replies[-1][1][0]["text"]


# ---- FM-02: source checks and draft ownership (F01, F04) ----------------
def test_two_allowed_users_cannot_act_on_each_others_drafts(tmp_path):
    ext = FakeExtractor()
    client, line, cal, store = make_app_two_users(tmp_path, ext)
    ext.next = event_output()
    post(client, text_event("聚餐"))
    draft_id = last_draft_id(line)
    post(client, postback("confirm", draft_id, user=OTHER, token="b1"))
    assert "找不到" in line.replies[-1][1][0]["text"]
    post(client, postback("ignore", draft_id, user=OTHER, token="b2"))
    assert "找不到" in line.replies[-1][1][0]["text"]
    assert cal.calls == 0 and store.get(draft_id).status == "pending"
    post(client, postback("confirm", draft_id, token="a1"))  # the owner still can
    assert len(cal.inserted) == 1 and store.get(draft_id).status == "confirmed"


def test_owner_can_still_ignore_after_other_users_attempt(tmp_path):
    ext = FakeExtractor()
    client, line, cal, store = make_app_two_users(tmp_path, ext)
    ext.next = event_output()
    post(client, text_event("聚餐"))
    draft_id = last_draft_id(line)
    post(client, postback("ignore", draft_id, user=OTHER, token="b1"))
    post(client, postback("ignore", draft_id, token="a1"))
    assert line.replies[-1][1][0]["text"] == "已忽略這筆行程。"
    assert store.get(draft_id).status == "ignored" and cal.calls == 0


def _group(ev):
    ev["source"] = {"type": "group", "groupId": "G1", "userId": USER}
    return ev


@pytest.mark.parametrize("send", [
    lambda c: post(c, text_event("明天開會"), secret="wrong"),
    lambda c: post(c, _group(text_event("明天開會"))),
    lambda c: post(c, text_event("明天開會", user="U_stranger")),
], ids=["bad_signature", "group", "stranger"])
def test_untrusted_sources_never_reach_extractor(env, send):
    client, ext, line, cal, store = env
    ext.next = event_output()
    send(client)
    assert ext.calls == 0 and store.created == [] and cal.calls == 0


def test_signed_but_malformed_body_is_rejected(env):
    client, ext, *_ = env
    body = b"not json"
    sig = base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()
    assert client.post("/callback", content=body, headers={"x-line-signature": sig}).status_code == 400
    assert ext.calls == 0


def test_missing_signature_is_rejected(env):
    client, ext, *_ = env
    assert client.post("/callback", content=b'{"events":[]}').status_code == 400


# ---- FM-03: rescheduling text only creates a new draft (F07) ------------
def test_reschedule_message_adds_new_draft_and_leaves_old_event(env):
    client, ext, line, cal, store = env
    first = new_draft(client, ext, line)
    post(client, postback("confirm", first))
    ext.next = ExtractionOutput(is_event=True, title="聚餐", start="2026-12-24T19:00", end="",
                                all_day=False, location="公館", confidence="high", reason="改期")
    post(client, text_event("聚餐改到 12/24 晚上七點", token="r5"))
    second = last_draft_id(line)
    assert second != first and store.get(second).status == "pending"
    assert store.get(first).status == "confirmed"
    old_event = cal.events[first]
    post(client, postback("confirm", second, token="r6"))
    assert set(cal.events) == {first, second} and cal.events[first] is old_event
    assert cal.events[first].start.startswith("2026-12-23T19:00")
    assert not hasattr(cal, "update") and not hasattr(cal, "delete")


def test_card_shows_year_for_next_year_dates(env):
    client, ext, line, *_ = env
    ext.next = ExtractionOutput(is_event=True, title="期末報告", start="2027-01-08", end="",
                                all_day=True, location="", confidence="high", reason="")
    post(client, text_event("期末報告 1/8 繳交"))
    body = line.replies[-1][1][0]["contents"]["body"]["contents"]
    assert "🕐 2027/1/8（五） 全天" in [c["text"] for c in body]
