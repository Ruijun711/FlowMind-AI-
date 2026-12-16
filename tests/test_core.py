from datetime import datetime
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
    assert call["model"] == "claude-opus-5-5"
    assert call["output_format"] is ExtractionOutput
    assert call["fallbacks"] == "default"
    prompt = call["messages"][0]["content"]
    assert "2026-12-16 10:00（星期三" in prompt and "2026-12-23(三)" in prompt


def test_extractor_handles_refusal():
    client, _ = fake_client(SimpleNamespace(stop_reason="refusal", parsed_output=None, stop_details=None))
    assert ClaudeExtractor(client=client).extract("x", NOW).draft is None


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
