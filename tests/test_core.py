from datetime import datetime

import pytest
from types import SimpleNamespace

from flowmind import cards
from flowmind.extractor import ClaudeExtractor, build_user_prompt
from flowmind.line_api import verify_signature
from flowmind.models import TAIPEI, EventDraft, ExtractionOutput
from flowmind.store import CONFIRMED, PENDING, DraftStore

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI)


def out(**kw) -> ExtractionOutput:
    base = dict(is_event=True, title="聚餐", start="2026-12-23T19:00", end="", all_day=False,
                location="公館", confidence="high", reason="")
    base.update(kw)
    return ExtractionOutput(**base)


# ---- models -----------------------------------------------------------
def test_timed_event_defaults_to_one_hour_in_taipei():
    d = EventDraft.from_output(out(), "原文")
    assert d.start == "2026-12-23T19:00:00+08:00"
    assert d.end == "2026-12-23T20:00:00+08:00"
    assert d.when_text() == "12/23（三） 19:00–20:00"


def test_end_before_start_is_fixed():
    d = EventDraft.from_output(out(end="2026-12-23T18:00"), "x")
    assert d.end == "2026-12-23T20:00:00+08:00"


def test_all_day_end_is_exclusive():
    d = EventDraft.from_output(out(start="2027-01-08", all_day=True), "x")
    assert (d.start, d.end) == ("2027-01-08", "2027-01-09")
    assert d.when_text() == "1/8（五） 全天"
    g = d.to_google_event()
    assert g["start"] == {"date": "2027-01-08"} and g["end"] == {"date": "2027-01-09"}


def test_not_event_or_bad_date_returns_none():
    assert EventDraft.from_output(out(is_event=False), "x") is None
    assert EventDraft.from_output(out(start="下週三"), "x") is None


def test_google_event_has_timezone_and_source():
    g = EventDraft.from_output(out(), "下禮拜三晚上七點聚餐").to_google_event()
    assert g["start"]["timeZone"] == "Asia/Taipei"
    assert g["location"] == "公館"
    assert "下禮拜三晚上七點聚餐" in g["description"]


# ---- extractor (fake Claude client) -------------------------------------
class FakeMessages:
    def __init__(self, response):
        self.response, self.calls = response, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def fake_client(response):
    msgs = FakeMessages(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def test_extractor_sends_date_table_and_parses():
    client, msgs = fake_client(SimpleNamespace(stop_reason="end_turn", parsed_output=out()))
    result = ClaudeExtractor(client=client).extract("下禮拜三晚上七點聚餐", NOW)
    assert result.draft.start.startswith("2026-12-23T19:00")
    call = msgs.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_format"] is ExtractionOutput
    assert "fallbacks" not in call and "betas" not in call
    prompt = call["messages"][0]["content"]
    assert "2026-12-16 10:00（星期三" in prompt and "2026-12-23(三)" in prompt


def test_extractor_handles_refusal():
    client, _ = fake_client(SimpleNamespace(stop_reason="refusal", parsed_output=None, stop_details=None))
    assert ClaudeExtractor(client=client).extract("x", NOW).draft is None


def test_refusal_details_never_reach_the_log(caplog):
    """Codex R3-M2: stop_details.explanation is free text that may quote the message."""
    secret = "機密：明天下午三點在醫院回診 U_owner reply-token-SECRET"
    details = SimpleNamespace(type="refusal", category="cyber", explanation=f"declined: {secret}")
    client, _ = fake_client(SimpleNamespace(stop_reason="refusal", parsed_output=None,
                                            stop_details=details))
    with caplog.at_level("DEBUG"):
        result = ClaudeExtractor(client=client).extract(secret, NOW)
    assert result.failed and "extraction refused" in caplog.text
    for private in ("機密", "U_owner", "reply-token-SECRET", "declined"):
        assert private not in caplog.text


def test_user_prompt_wraps_message():
    assert "<message>\n嗨\n</message>" in build_user_prompt("嗨", NOW)


# ---- LINE signature -----------------------------------------------------
def test_signature():
    import base64, hashlib, hmac
    body = b'{"events":[]}'
    sig = base64.b64encode(hmac.new(b"secret", body, hashlib.sha256).digest()).decode()
    assert verify_signature(body, sig, "secret")
    assert not verify_signature(body, sig, "other")
    assert not verify_signature(body, None, "secret")


# ---- cards ------------------------------------------------------------
def test_card_contains_postback_ids_and_low_confidence_note():
    d = EventDraft.from_output(out(confidence="low"), "x")
    card = cards.confirm_card("abc", d)
    datas = [b["action"]["data"] for b in card["contents"]["footer"]["contents"]]
    assert datas == ["action=confirm&id=abc", "action=ignore&id=abc"]
    texts = [c["text"] for c in card["contents"]["body"]["contents"]]
    assert any("很不確定" in t for t in texts)


# ---- store ------------------------------------------------------------
def test_store_transition_happens_once(tmp_path):
    store = DraftStore(str(tmp_path / "t.db"))
    draft_id = store.create("U1", EventDraft.from_output(out(), "x"))
    assert store.transition(draft_id, "U1", PENDING, CONFIRMED)
    assert not store.transition(draft_id, "U1", PENDING, CONFIRMED)
    assert store.get(draft_id).status == CONFIRMED


def test_store_rejects_other_user(tmp_path):
    store = DraftStore(str(tmp_path / "t.db"))
    draft_id = store.create("U1", EventDraft.from_output(out(), "x"))
    assert not store.transition(draft_id, "U2", PENDING, CONFIRMED)


# ---- FM-03: card content (F03) -------------------------------------------
TODAY = NOW.date()


def card_texts(d, today=TODAY):
    card = cards.confirm_card("abc", d, today=today)
    return [c["text"] for c in card["contents"]["body"]["contents"]], card["altText"]


def test_all_day_next_year_shows_year_on_card():
    d = EventDraft.from_output(out(start="2027-01-08", all_day=True, location=""), "期末報告 1/8 繳交")
    texts, alt = card_texts(d)
    assert "🕐 2027/1/8（五） 全天" in texts and "2027/1/8" in alt
    assert not any(t.startswith("📍") for t in texts)  # no location line when empty


def test_multi_day_all_day_across_new_year():
    d = EventDraft.from_output(out(start="2026-12-31", end="2027-01-02", all_day=True), "x")
    assert (d.start, d.end) == ("2026-12-31", "2027-01-03")
    assert d.when_text(TODAY) == "12/31（四） – 2027/1/2（六） 全天"


def test_same_year_dates_have_no_year():
    d = EventDraft.from_output(out(), "x")
    assert d.when_text(TODAY) == "12/23（三） 19:00–20:00"


def test_explicit_overnight_event_shows_both_days():
    d = EventDraft.from_output(out(start="2026-12-31T23:00", end="2027-01-01T01:00"), "跨年")
    assert d.when_text(TODAY) == "12/31（四） 23:00 – 2027/1/1（五） 01:00"
    assert not d.end_adjusted
    texts, _ = card_texts(d)
    assert not any("⚠️" in t for t in texts)


@pytest.mark.parametrize("end", ["2026-12-31T01:00", "2026-12-31T23:00"], ids=["earlier", "equal"])
def test_end_not_after_start_defaults_to_one_hour_and_warns(end):
    d = EventDraft.from_output(out(start="2026-12-31T23:00", end=end), "x")
    assert d.end_adjusted and d.end == "2027-01-01T00:00:00+08:00"
    texts, _ = card_texts(d)
    assert cards.END_ADJUSTED_NOTE in texts


@pytest.mark.parametrize("confidence, note", [
    ("high", None),
    ("medium", cards.CONFIDENCE_NOTE["medium"]),
    ("low", cards.CONFIDENCE_NOTE["low"]),
])
def test_confidence_notes(confidence, note):
    texts, _ = card_texts(EventDraft.from_output(out(confidence=confidence), "x"))
    warnings = [t for t in texts if t.startswith("⚠️")]
    assert warnings == ([note] if note else [])


def test_drafts_saved_before_end_adjusted_field_still_load(tmp_path):
    d = EventDraft.from_output(out(), "x").to_dict()
    del d["end_adjusted"]  # rows written by earlier versions
    assert EventDraft.from_dict(d).end_adjusted is False


# ---- store: write lease and schema upgrade --------------------------------
def test_store_upgrades_old_schema_and_marks_old_rows_legacy(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE drafts (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, payload TEXT NOT NULL,
                    status TEXT NOT NULL, calendar_link TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""")
    import json
    conn.execute("INSERT INTO drafts VALUES ('old', 'U1', ?, 'pending', '', '2026-12-01')",
                 (json.dumps({k: v for k, v in EventDraft.from_output(out(), "x").to_dict().items()
                              if k != "end_adjusted"}),))
    conn.commit(); conn.close()
    store = DraftStore(path)
    assert store.get("old").write_version == 0
    assert not store.claim_insert("old", "U1", "a")
    new_id = store.create("U1", EventDraft.from_output(out(), "x"))
    assert store.get(new_id).write_version == 1 and store.claim_insert(new_id, "U1", "a")


def test_store_lease_blocks_second_claim_until_expired(tmp_path):
    from datetime import timedelta, timezone
    store = DraftStore(str(tmp_path / "t.db"))
    draft_id = store.create("U1", EventDraft.from_output(out(), "x"))
    t0 = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)
    assert store.claim_insert(draft_id, "U1", "a", now=t0)
    assert not store.claim_insert(draft_id, "U1", "b", now=t0 + timedelta(minutes=4))
    assert not store.claim_insert(draft_id, "U2", "c", now=t0 + timedelta(minutes=6))
    assert store.claim_insert(draft_id, "U1", "b", now=t0 + timedelta(minutes=6))
    assert not store.release_insert(draft_id, "a") and store.release_insert(draft_id, "b")
    assert store.get(draft_id).status == PENDING


def test_concurrent_upgrade_of_old_database_does_not_fail(tmp_path):
    import sqlite3
    import threading
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE drafts (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, payload TEXT NOT NULL,
                    status TEXT NOT NULL, calendar_link TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""")
    conn.commit(); conn.close()
    errors, start = [], threading.Barrier(8)

    def open_store():
        start.wait()
        try:
            DraftStore(path)
        except Exception as e:  # e.g. "duplicate column name"
            errors.append(e)

    threads = [threading.Thread(target=open_store) for _ in range(8)]
    for t in threads: t.start()
    for t in threads: t.join(10)
    assert errors == []
    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(drafts)")}
    assert {"attempt_id", "attempt_started", "write_version"} <= cols



def test_lease_expiry_boundary_at_microseconds(tmp_path):
    """Lease is taken over only strictly after 5 minutes, whatever timezone `now` carries."""
    from datetime import timedelta, timezone
    from flowmind.store import INSERT_LEASE
    store = DraftStore(str(tmp_path / "d.db"))
    draft_id = store.create("U", EventDraft.from_output(ExtractionOutput(
        is_event=True, title="t", start="2026-12-23T19:00:00+08:00", end="", all_day=False,
        location="", confidence="high", reason=""), "x"))
    start = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)  # whole second
    assert store.claim_insert(draft_id, "U", "A", now=start)
    assert not store.claim_insert(draft_id, "U", "B", now=start + INSERT_LEASE)
    same_moment_taipei = (start + INSERT_LEASE).astimezone(TAIPEI)
    assert not store.claim_insert(draft_id, "U", "B", now=same_moment_taipei)
    assert store.claim_insert(draft_id, "U", "B",
                              now=(start + INSERT_LEASE + timedelta(microseconds=1)).astimezone(TAIPEI))



def test_upgrade_from_previous_version_adds_calendar_written_and_keeps_state(tmp_path):
    """Database from 7b35e71 (has write_version, no calendar_written)."""
    import json, sqlite3
    path = str(tmp_path / "v1.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE drafts (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, payload TEXT NOT NULL,
                    status TEXT NOT NULL, calendar_link TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                    attempt_id TEXT NOT NULL DEFAULT '', attempt_started TEXT NOT NULL DEFAULT '',
                    write_version INTEGER NOT NULL DEFAULT 0)""")
    payload = json.dumps(EventDraft.from_output(out(), "x").to_dict())
    for row_id, status, link in (("c", "confirmed", "https://l"), ("i", "ignored", ""), ("p", "pending", "")):
        conn.execute("INSERT INTO drafts (id, user_id, payload, status, calendar_link, created_at, write_version)"
                     " VALUES (?, 'U1', ?, ?, ?, '2026-12-17', 1)", (row_id, payload, status, link))
    conn.commit(); conn.close()
    store = DraftStore(path)
    for row_id, status in (("c", "confirmed"), ("i", "ignored"), ("p", "pending")):
        got = store.get(row_id)
        assert got.status == status and got.write_version == 1 and got.calendar_written is False
    assert store.claim_insert("p", "U1", "a") and store.finish_insert("p", "") == "confirmed"
    assert store.get("p").calendar_written



@pytest.mark.parametrize("model, with_fallback", [
    ("claude-opus-5-5", True), ("claude-sonnet-5-5", True), ("claude-haiku-5-5", False),
    ("some-future-model", False),
])
def test_fallback_parameters_only_for_models_that_accept_them(model, with_fallback):
    client, msgs = fake_client(SimpleNamespace(stop_reason="end_turn", parsed_output=out()))
    ClaudeExtractor(client=client, model=model, effort="low").extract("明天開會", NOW)
    call = msgs.calls[-1]
    assert call["model"] == model and call["output_config"] == {"effort": "low"}
    assert ("fallbacks" in call) == with_fallback and ("betas" in call) == with_fallback



def test_extractor_reports_served_model_and_fallback():
    usage = SimpleNamespace(iterations=[SimpleNamespace(type="message"), SimpleNamespace(type="fallback_message")])
    client, _ = fake_client(SimpleNamespace(stop_reason="end_turn", parsed_output=out(),
                                            model="claude-opus-4-8", usage=usage))
    result = ClaudeExtractor(client=client).extract("明天開會", NOW)
    assert result.served_model == "claude-opus-4-8" and result.used_fallback
    client, _ = fake_client(SimpleNamespace(stop_reason="end_turn", parsed_output=out()))  # no fields
    result = ClaudeExtractor(client=client).extract("明天開會", NOW)
    assert result.served_model == "" and not result.used_fallback
