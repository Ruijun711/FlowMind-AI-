import base64
import hashlib
import hmac
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from flowmind.app import (MSG_CALENDAR_CONFLICT, MSG_CALENDAR_UNKNOWN, MSG_ERROR, MSG_IN_PROGRESS,
                          MSG_ADDED_AFTER_IGNORE, MSG_BAD_DATE, MSG_LEGACY_DRAFT, MSG_NO_EVENT, create_app)
from flowmind.calendar_client import CalendarConflict
from flowmind.extractor import ClaudeExtractor, ExtractResult
from flowmind.models import TAIPEI, EventDraft, ExtractionOutput
from flowmind.app import _safe_error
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
        self.link = None  # None: a link per draft; "": Google returned no htmlLink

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
        return f"https://calendar.google.com/event?eid={draft_id}" if self.link is None else self.link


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
BAD_DATE_OUTPUT = ExtractionOutput(is_event=True, title="聚餐", start="下週某天", end="", all_day=False,
                                   location="", confidence="low", reason="日期不明")


@pytest.mark.parametrize("stop_reason, parsed_output, expected", [
    ("refusal", None, MSG_ERROR),
    ("max_tokens", None, MSG_ERROR),
    ("end_turn", CHAT_OUTPUT, MSG_NO_EVENT),  # genuine chat, even with reason text "refusal"
    ("end_turn", BAD_DATE_OUTPUT, MSG_BAD_DATE),  # model says event, date unusable: not "no event"
], ids=["refusal", "max_tokens_no_output", "genuine_chat", "event_with_unusable_date"])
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


def stale(minutes=10):
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def test_click_while_another_attempt_is_writing_does_not_write(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    assert store.claim_insert(draft_id, USER, "attempt-A")  # first click still in flight
    post(client, postback("confirm", draft_id))
    post(client, postback("ignore", draft_id, token="r3"))
    assert cal.calls == 0
    assert all(r[1][0]["text"] == MSG_IN_PROGRESS for r in line.replies[-2:])
    assert store.get(draft_id).status == "inserting"


def test_failed_click_cannot_undo_a_successful_one(env):
    """Codex H1: A succeeds; a later failure of another click must not reopen the draft."""
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    assert store.claim_insert(draft_id, USER, "attempt-A", now=stale())  # A stalls past lease
    cal.lose_response = True
    post(client, postback("confirm", draft_id))  # B takes over, then times out
    assert store.get(draft_id).status == "pending"
    assert not store.release_insert(draft_id, "attempt-A")  # A's late failure is ignored
    cal.lose_response = False
    post(client, postback("confirm", draft_id, token="r3"))
    store.finish_insert(draft_id, "late-link-from-A")  # A's late success is harmless
    assert not store.release_insert(draft_id, "attempt-A")
    assert store.get(draft_id).status == "confirmed" and len(cal.inserted) == 1


def test_attempt_that_stopped_mid_write_is_resumed_after_lease(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    assert store.claim_insert(draft_id, USER, "crashed", now=stale())  # server died mid-insert
    post(client, postback("confirm", draft_id))
    post(client, postback("confirm", draft_id, token="r3"))
    assert len(cal.inserted) == 1 and cal.calls == 1
    assert "已加入日曆" in line.replies[-2][1][0]["text"]
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"]


def test_interrupted_draft_cannot_be_finished_by_another_user(tmp_path):
    client, line, cal, store = make_app_two_users(tmp_path)
    draft_id = store.create(USER, EventDraft.from_output(event_output(), "聚餐"))
    assert store.claim_insert(draft_id, USER, "crashed", now=stale())
    post(client, postback("confirm", draft_id, user=OTHER))
    assert cal.calls == 0 and "找不到" in line.replies[-1][1][0]["text"]


def test_success_without_link_is_final(env):
    """Codex M1: completion is the confirmed state, not the presence of a link."""
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    cal.link = ""
    post(client, postback("confirm", draft_id))
    assert "已加入日曆" in line.replies[-1][1][0]["text"]
    cal.fail = True
    post(client, postback("confirm", draft_id, token="r3"))
    assert cal.calls == 1 and "已經加入日曆了" in line.replies[-1][1][0]["text"]
    assert store.get(draft_id).status == "confirmed"


def legacy_draft(store, status="pending", link=""):
    """A row written before idempotent writes: write_version 0."""
    draft_id = store.create(USER, EventDraft.from_output(event_output(), "聚餐"))
    with closing(store._conn()) as conn, conn:
        conn.execute("UPDATE drafts SET write_version = 0, status = ?, calendar_link = ? WHERE id = ?",
                     (status, link, draft_id))
    return draft_id


@pytest.mark.parametrize("status", ["pending", "confirmed"])
def test_legacy_draft_is_not_written_automatically(env, status):
    """Codex H2: an old draft may already have an event under a Google-assigned id."""
    client, _, line, cal, store = env
    draft_id = legacy_draft(store, status)
    post(client, postback("confirm", draft_id))
    assert cal.calls == 0 and line.replies[-1][1][0]["text"] == MSG_LEGACY_DRAFT
    assert store.get(draft_id).status == status


def test_legacy_confirmed_with_link_still_reports_added(env):
    client, _, line, cal, store = env
    draft_id = legacy_draft(store, "confirmed", "https://calendar.google.com/old")
    post(client, postback("confirm", draft_id))
    assert cal.calls == 0 and "已經加入日曆了" in line.replies[-1][1][0]["text"]


def test_legacy_draft_can_still_be_ignored(env):
    client, _, line, cal, store = env
    draft_id = legacy_draft(store)
    post(client, postback("ignore", draft_id))
    assert store.get(draft_id).status == "ignored" and cal.calls == 0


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


# ---- FM-06 prep: timing log without private data -------------------------
def test_timing_log_has_durations_but_no_text_or_ids(env, caplog):
    client, ext, line, *_ = env
    ext.next = event_output()
    ev = text_event("下禮拜三晚上七點在公館聚餐", token="secret-reply-token")
    ev["timestamp"] = int(datetime(2026, 12, 16, 9, 59, 58, tzinfo=TAIPEI).timestamp() * 1000)
    with caplog.at_level("INFO", logger="flowmind.app"):
        post(client, ev)
    timing = [r.getMessage() for r in caplog.records if r.getMessage().startswith("timing")]
    assert len(timing) == 1
    msg = timing[0]
    assert "outcome=card" in msg and "reply_ok=True" in msg and "line_to_reply_ms=2000" in msg
    assert "extract_ms=" in msg
    for private in ("聚餐", "公館", USER, "secret-reply-token"):
        assert private not in caplog.text


def test_timing_log_records_failed_reply(env, caplog):
    client, ext, line, *_ = env
    line.reply = lambda token, messages: (_ for _ in ()).throw(RuntimeError("expired token"))
    with caplog.at_level("INFO", logger="flowmind.app"):
        post(client, text_event("哈哈"))
    assert any("outcome=no_event" in r.getMessage() and "reply_ok=False" in r.getMessage()
               and "line_to_reply_ms=None" in r.getMessage() for r in caplog.records)


def test_truly_concurrent_double_click_writes_once(env):
    """Codex H1/M3: two requests in parallel threads; the second arrives mid-write."""
    import threading
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    entered, release = threading.Event(), threading.Event()
    original = cal.insert

    def slow_insert(draft, did):
        entered.set()
        assert release.wait(5)
        return original(draft, did)

    cal.insert = slow_insert
    first = threading.Thread(target=post, args=(TestClient(client.app), postback("confirm", draft_id, token="A")))
    first.start()
    assert entered.wait(5)
    post(TestClient(client.app), postback("confirm", draft_id, token="B"))
    release.set()
    first.join(5)
    by_token = {token: msgs[0]["text"] for token, msgs in line.replies if token in ("A", "B")}
    assert by_token["B"] == MSG_IN_PROGRESS and "已加入日曆" in by_token["A"]
    assert cal.calls == 1 and store.get(draft_id).status == "confirmed"


# ---- Codex round 2: expired-lease interleavings and log privacy ----------
def expire_lease(store, draft_id):
    with closing(store._conn()) as conn, conn:
        conn.execute("UPDATE drafts SET attempt_started = '2000-01-01T00:00:00.000000+00:00' WHERE id = ?",
                     (draft_id,))


def test_late_success_after_user_ignored_keeps_ignored_and_says_event_exists(env):
    """A stalls past its lease; B takes over and fails; the user ignores; then A succeeds."""
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    original = cal.insert

    def stalled_then_succeeds(draft, did):
        expire_lease(store, did)
        assert store.claim_insert(did, USER, "attempt-B") and store.release_insert(did, "attempt-B")
        assert store.transition(did, USER, "pending", "ignored")
        return original(draft, did)

    cal.insert = stalled_then_succeeds
    post(client, postback("confirm", draft_id))
    assert line.replies[-1][1][0]["text"].startswith(MSG_ADDED_AFTER_IGNORE)
    assert store.get(draft_id).status == "ignored"


def test_failure_after_another_attempt_succeeded_reports_success_state(env):
    """B holds the lease, A's late success lands, then B fails: B must not say 'failed'."""
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)

    def other_attempt_finishes_then_this_fails(draft, did):
        store.finish_insert(did, "https://calendar.google.com/from-A")
        raise TimeoutError("lost")

    cal.insert = other_attempt_finishes_then_this_fails
    post(client, postback("confirm", draft_id))
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"]
    stored = store.get(draft_id)
    assert stored.status == "confirmed" and stored.calendar_link.endswith("from-A")


def test_first_link_is_kept_when_a_late_attempt_also_finishes(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    post(client, postback("confirm", draft_id))
    first_link = store.get(draft_id).calendar_link
    assert store.finish_insert(draft_id, "https://other") == "confirmed"
    assert store.get(draft_id).calendar_link == first_link


def test_error_logs_never_contain_text_user_id_or_tokens(env, caplog):
    client, ext, line, cal, store = env
    secret_text = "機密：明天下午三點在醫院回診"
    ext_fail = RuntimeError(f"bad input {secret_text} from {USER}")
    ext.extract = lambda text, now: (_ for _ in ()).throw(ext_fail)
    line.reply = lambda token, messages: (_ for _ in ()).throw(RuntimeError(f"token {token} expired"))
    with caplog.at_level("DEBUG"):
        post(client, text_event(secret_text, token="reply-token-SECRET"))
        ext.extract = FakeExtractor().extract
        draft_id = store.create(USER, EventDraft.from_output(event_output(), secret_text))
        cal.insert = lambda draft, did: (_ for _ in ()).throw(RuntimeError(f"{draft.source_text} {did}"))
        post(client, postback("confirm", draft_id, token="reply-token-SECRET2"))
    assert "extraction failed: RuntimeError" in caplog.text
    assert "calendar insert failed: RuntimeError" in caplog.text
    for private in (secret_text, USER, "reply-token-SECRET", draft_id):
        assert private not in caplog.text



# ---- Codex round 3 ----------------------------------------------------------
def test_late_success_on_ignored_card_is_remembered_when_reply_is_lost(env):
    """R3-M1: A's 'event created' reply fails; clicking the card later must still say so."""
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    original_insert, original_reply = cal.insert, line.reply

    def stalled_then_succeeds(draft, did):
        expire_lease(store, did)
        assert store.claim_insert(did, USER, "attempt-B") and store.release_insert(did, "attempt-B")
        assert store.transition(did, USER, "pending", "ignored")
        line.reply = lambda token, messages: (_ for _ in ()).throw(RuntimeError("token expired"))
        return original_insert(draft, did)

    cal.insert = stalled_then_succeeds
    post(client, postback("confirm", draft_id))
    stored = store.get(draft_id)
    assert stored.status == "ignored" and stored.calendar_written and stored.calendar_link
    line.reply = original_reply
    calls = cal.calls
    for action, token in (("confirm", "later-1"), ("ignore", "later-2")):
        post(client, postback(action, draft_id, token=token))
        text = line.replies[-1][1][0]["text"]
        assert text.startswith(MSG_ADDED_AFTER_IGNORE) and stored.calendar_link in text
    assert cal.calls == calls  # no further Google writes


def test_plain_ignored_card_is_not_reported_as_written(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    post(client, postback("ignore", draft_id))
    post(client, postback("confirm", draft_id, token="r9"))
    assert "已經忽略" in line.replies[-1][1][0]["text"] and not store.get(draft_id).calendar_written


def test_late_success_on_pending_draft_confirms_and_stops_writing(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)

    def stalled_then_succeeds(draft, did):
        expire_lease(store, did)
        assert store.claim_insert(did, USER, "attempt-B") and store.release_insert(did, "attempt-B")
        return f"https://calendar.google.com/event?eid={did}"

    cal.insert = stalled_then_succeeds
    post(client, postback("confirm", draft_id))
    assert store.get(draft_id).status == "confirmed" and store.get(draft_id).calendar_written
    post(client, postback("confirm", draft_id, token="r9"))
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"]


@pytest.mark.parametrize("status,shown", [
    (503, "status=503"), ("409", "status=409"), (100, "status=100"), (599, "status=599"),
    (99, ""), (600, ""), (True, ""), (9999, ""), (503.9, ""), (float("inf"), ""), (float("nan"), ""),
    ("5_03", ""), (" 503", ""), ("５０３", ""), ("U_owner reply-token-SECRET", ""), (SimpleNamespace(), ""),
])
def test_safe_error_only_prints_valid_http_codes(status, shown):
    """R3-M2: an arbitrary object's repr must not leak into the log line."""
    err = RuntimeError("secret")
    err.response = SimpleNamespace(status_code=status)
    text = _safe_error(err)
    assert text == "RuntimeError" + (f" {shown}" if shown else "")



def test_late_success_without_link_then_reclick_does_not_write_again(env):
    client, ext, line, cal, store = env
    draft_id = new_draft(client, ext, line)
    cal.link = ""
    post(client, postback("confirm", draft_id))
    stored = store.get(draft_id)
    assert stored.status == "confirmed" and stored.calendar_written and stored.calendar_link == ""
    post(client, postback("confirm", draft_id, token="r9"))
    assert "已經加入日曆了" in line.replies[-1][1][0]["text"] and cal.calls == 1



def test_unusable_date_is_logged_as_bad_date_not_no_event(tmp_path, caplog):
    extractor = ClaudeExtractor(client=fake_provider("end_turn", BAD_DATE_OUTPUT))
    client, line, cal, store = make_app(tmp_path, extractor)
    with caplog.at_level("INFO"):
        post(client, text_event("改天找時間聚餐"))
    assert "outcome=bad_date" in caplog.text and "改天" not in caplog.text
    assert store.created == []


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_public_server_exposes_no_api_docs(env, path):
    # Through the HTTPS tunnel the server is public; only /callback and /healthz should answer.
    client, *_ = env
    assert client.get(path).status_code == 404
    assert client.get("/healthz").json() == {"ok": True}
