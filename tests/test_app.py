import base64
import hashlib
import hmac
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from flowmind.app import MSG_ERROR, MSG_NO_EVENT, create_app
from flowmind.extractor import ClaudeExtractor, ExtractResult
from flowmind.models import TAIPEI, EventDraft, ExtractionOutput
from flowmind.store import DraftStore

SECRET = "test-secret"
USER = "U_owner"


class FakeExtractor:
    def __init__(self):
        self.next = None
        self.error = False

    def extract(self, text, now):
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
    def __init__(self):
        self.inserted = []
        self.fail = False

    def insert(self, draft):
        if self.fail:
            raise RuntimeError("google down")
        self.inserted.append(draft)
        return "https://calendar.google.com/event?eid=1"


class SpyStore(DraftStore):
    def __init__(self, path):
        super().__init__(path)
        self.created = []

    def create(self, user_id, draft):
        self.created.append(draft)
        return super().create(user_id, draft)


def make_app(tmp_path, extractor):
    line, cal = FakeLine(), FakeCalendar()
    store = SpyStore(str(tmp_path / "app.db"))
    app = create_app(channel_secret=SECRET, allowed_user_ids=frozenset({USER}), extractor=extractor,
                     line=line, calendar=cal, store=store,
                     clock=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI))
    return TestClient(app), line, cal, store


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
    assert len(cal.inserted) == 1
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
