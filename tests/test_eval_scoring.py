import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowmind.models import EventDraft, ExtractionOutput

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "eval" / "samples.jsonl"
spec = importlib.util.spec_from_file_location("run_eval", ROOT / "eval" / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)


def draft(start, all_day=False):
    return EventDraft.from_output(ExtractionOutput(
        is_event=True, title="t", start=start, end="", all_day=all_day,
        location="", confidence="high", reason=""), "x")


def test_samples_file_has_20_entries():
    assert len(run_eval.load_samples(ROOT / "eval" / "samples.jsonl")) == 20


def test_score_rules():
    timed = {"is_event": True, "start": "2026-12-23T19:00", "all_day": False}
    assert run_eval.score(timed, draft("2026-12-23T19:00"))[0]
    assert not run_eval.score(timed, draft("2026-12-23T07:00"))[0]
    assert not run_eval.score(timed, None)[0]
    allday = {"is_event": True, "start": "2027-01-08", "all_day": True}
    assert run_eval.score(allday, draft("2027-01-08", all_day=True))[0]
    assert not run_eval.score(allday, draft("2027-01-08T09:00"))[0]
    chat = {"is_event": False}
    assert run_eval.score(chat, None)[0]
    assert not run_eval.score(chat, draft("2026-12-23T19:00"))[0]


# ---- run_eval.main with real ClaudeExtractor and a fake provider ----------
def response(stop_reason="end_turn", parsed=None):
    return SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed, stop_details=None)


def output(is_event, start="", all_day=False, reason=""):
    return ExtractionOutput(is_event=is_event, title="t" if is_event else "", start=start, end="",
                            all_day=all_day, location="", confidence="high", reason=reason)


REFUSAL = response("refusal")
MAX_TOKENS = response("max_tokens")
MISSED = response(parsed=output(False))
CHAT = response(parsed=output(False, reason="refusal"))
BAD_DATE = response(parsed=output(True, start="not-a-date"))


def run_main(monkeypatch, capsys, overrides):
    """All samples answered correctly except `overrides` {sample id: provider response}.

    Responses are served in sample-file order; no inspection of the prompt."""
    samples = run_eval.load_samples(SAMPLES)
    assert [s["id"] for s in samples] == list(range(1, 21))
    assert set(overrides) <= {s["id"] for s in samples}
    responses = [overrides.get(s["id"]) or response(
        parsed=output(s["is_event"], s.get("start", ""), s.get("all_day", False))) for s in samples]
    calls = []

    def parse(**kwargs):
        calls.append(kwargs)
        return responses[len(calls) - 1]

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    monkeypatch.setattr("anthropic.Anthropic", lambda *a, **k: client)
    monkeypatch.setattr(sys, "argv", ["run_eval.py", str(SAMPLES)])
    with pytest.raises(SystemExit) as exit_info:
        run_eval.main()
    assert len(calls) == len(samples) == 20  # every sample processed despite failures
    return exit_info.value.code, capsys.readouterr().out


@pytest.mark.parametrize("chat_failure", [REFUSAL, MAX_TOKENS, BAD_DATE],
                         ids=["refusal", "max_tokens", "bad_date"])
def test_failed_chat_scores_zero_and_17_of_20_fails(monkeypatch, capsys, chat_failure):
    code, out = run_main(monkeypatch, capsys, {10: chat_failure, 1: MISSED, 2: MISSED})
    assert "17/20" in out and code == 1


def test_failures_stay_in_denominator_and_18_of_20_passes(monkeypatch, capsys):
    code, out = run_main(monkeypatch, capsys, {1: REFUSAL, 2: MAX_TOKENS, 10: CHAT})
    assert "18/20" in out and code == 0
