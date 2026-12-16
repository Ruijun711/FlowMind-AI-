import importlib.util
from pathlib import Path

from flowmind.models import EventDraft, ExtractionOutput

ROOT = Path(__file__).resolve().parents[1]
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
