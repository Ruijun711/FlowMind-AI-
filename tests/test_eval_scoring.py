import importlib.util
import json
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


def run_main(monkeypatch, capsys, overrides, extra_args=()):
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
        answer = responses[len(calls) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    monkeypatch.setattr("anthropic.Anthropic", lambda *a, **k: client)
    monkeypatch.setattr(sys, "argv", ["run_eval.py", str(SAMPLES), *extra_args])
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


def test_api_error_counts_as_wrong_and_run_continues(monkeypatch, capsys):
    code, out = run_main(monkeypatch, capsys, {3: RuntimeError("overloaded"), 4: RuntimeError("x")})
    assert "18/20" in out and code == 0 and "呼叫失敗（RuntimeError）" in out


def test_contradictory_sample_5_is_listed_separately(monkeypatch, capsys):
    _, out = run_main(monkeypatch, capsys, {})
    assert "另列 #5：✓" in out and "星期二" in out
    _, out = run_main(monkeypatch, capsys, {5: MISSED})
    assert "另列 #5：✗" in out


def test_out_file_records_results_without_secrets(monkeypatch, capsys, tmp_path):
    target = tmp_path / "result.json"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-appear")
    run_main(monkeypatch, capsys, {1: MISSED}, extra_args=["--out", str(target)])
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["correct"] == 19 and data["total"] == 20 and data["passed"] is True
    assert data["samples"][0]["ok"] is False and "sk-" not in target.read_text(encoding="utf-8")


def test_out_into_missing_nested_folder_is_created(monkeypatch, capsys, tmp_path):
    target = tmp_path / "results" / "2026" / "fixed.json"
    run_main(monkeypatch, capsys, {}, extra_args=["--out", str(target)])
    assert json.loads(target.read_text(encoding="utf-8"))["correct"] == 20


def no_paid_calls(monkeypatch, args):
    calls = []
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
        parse=lambda **kw: calls.append(kw))))
    monkeypatch.setattr("anthropic.Anthropic", lambda *a, **k: client)
    monkeypatch.setattr(sys, "argv", ["run_eval.py", *args])
    with pytest.raises((SystemExit, OSError)) as info:
        run_eval.main()
    return calls, info.value


def test_unwritable_out_fails_before_any_paid_call(monkeypatch, tmp_path):
    calls, _ = no_paid_calls(monkeypatch, [str(SAMPLES), "--out", str(tmp_path)])  # a folder
    assert calls == []


def test_existing_result_is_not_touched_without_force(monkeypatch, tmp_path):
    """Codex R3-M3: the pre-check used to empty an earlier paid result."""
    target = tmp_path / "result.json"
    target.write_text('{"earlier": "paid run"}', encoding="utf-8")
    calls, err = no_paid_calls(monkeypatch, [str(SAMPLES), "--out", str(target)])
    assert calls == [] and "--force" in str(err)
    assert target.read_text(encoding="utf-8") == '{"earlier": "paid run"}'


def test_out_pointing_at_samples_is_refused_and_samples_unchanged(monkeypatch, tmp_path):
    samples = tmp_path / "samples.jsonl"
    original = SAMPLES.read_text(encoding="utf-8")
    samples.write_text(original, encoding="utf-8")
    for extra in ([], ["--force"]):
        calls, _ = no_paid_calls(monkeypatch, [str(samples), "--out", str(samples), *extra])
        assert calls == [] and samples.read_text(encoding="utf-8") == original


def test_force_replaces_existing_result_only_at_the_end(monkeypatch, capsys, tmp_path):
    target = tmp_path / "result.json"
    target.write_text("old", encoding="utf-8")
    run_main(monkeypatch, capsys, {}, extra_args=["--out", str(target), "--force"])
    assert json.loads(target.read_text(encoding="utf-8"))["correct"] == 20
    assert [f.name for f in tmp_path.iterdir()] == ["result.json"]  # no leftover temp files


def test_interrupted_run_keeps_existing_result(monkeypatch, capsys, tmp_path):
    target = tmp_path / "result.json"
    target.write_text("old", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["run_eval.py", str(SAMPLES), "--out", str(target), "--force"])

    def parse(**kw):
        raise KeyboardInterrupt

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    monkeypatch.setattr("anthropic.Anthropic", lambda *a, **k: client)
    with pytest.raises(KeyboardInterrupt):
        run_eval.main()
    assert target.read_text(encoding="utf-8") == "old"



# ---- Codex round 4: committing the result file --------------------------------
def test_result_created_by_another_run_meanwhile_is_not_replaced(monkeypatch, capsys, tmp_path):
    """R4-M1: two runs pass the pre-check for the same new name; the later one must not
    overwrite the earlier paid result."""
    target = tmp_path / "result.json"
    real_prepare = run_eval.prepare_out

    def prepare_then_other_run_finishes(*a, **k):
        path = real_prepare(*a, **k)
        target.write_text("first run", encoding="utf-8")
        return path

    monkeypatch.setattr(run_eval, "prepare_out", prepare_then_other_run_finishes)
    code, out = run_main(monkeypatch, capsys, {}, extra_args=["--out", str(target)])
    assert target.read_text(encoding="utf-8") == "first run"
    kept = [f for f in tmp_path.iterdir() if f.name != "result.json"]
    assert len(kept) == 1 and json.loads(kept[0].read_text(encoding="utf-8"))["correct"] == 20
    assert str(kept[0]) in str(code)  # the message names where the result was kept


def test_failed_replace_keeps_new_result_and_old_file(monkeypatch, capsys, tmp_path):
    """R4-M2: os.replace fails after the paid run (locked file): keep both results."""
    target = tmp_path / "result.json"
    target.write_text("old", encoding="utf-8")

    def locked(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(run_eval.os, "replace", locked)
    code, _ = run_main(monkeypatch, capsys, {}, extra_args=["--out", str(target), "--force"])
    assert target.read_text(encoding="utf-8") == "old"
    kept = [f for f in tmp_path.iterdir() if f.name != "result.json"]
    assert len(kept) == 1 and str(kept[0]) in str(code)
    assert json.loads(kept[0].read_text(encoding="utf-8"))["total"] == 20


def test_read_only_target_with_force_fails_before_any_paid_call(monkeypatch, tmp_path):
    import os, stat
    target = tmp_path / "result.json"
    target.write_text("old", encoding="utf-8")
    os.chmod(target, stat.S_IREAD)
    try:
        calls, err = no_paid_calls(monkeypatch, [str(SAMPLES), "--out", str(target), "--force"])
        assert calls == [] and "唯讀" in str(err)
    finally:
        os.chmod(target, stat.S_IREAD | stat.S_IWRITE)


# ---- choosing the model to evaluate -----------------------------------------
def run_with_model(monkeypatch, capsys, tmp_path, extra_args, fallback_ids=()):
    samples = run_eval.load_samples(SAMPLES)
    calls = []

    before_first_call = []

    def parse(**kw):
        if not calls:  # no assertion here: run_eval would swallow it as an API error
            before_first_call.append(capsys.readouterr().out)
        calls.append(kw)
        s = samples[len(calls) - 1]
        reply = response(parsed=output(s["is_event"], s.get("start", ""), s.get("all_day", False)))
        if s["id"] in fallback_ids:
            reply.model = "claude-opus-4-8"
            reply.usage = SimpleNamespace(iterations=[SimpleNamespace(type="message"),
                                                      SimpleNamespace(type="fallback_message")])
        else:
            reply.model = kw["model"]
        return reply

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    monkeypatch.setattr("anthropic.Anthropic", lambda *a, **k: client)
    target = tmp_path / "r.json"
    monkeypatch.setattr(sys, "argv", ["run_eval.py", str(SAMPLES), "--out", str(target), *extra_args])
    with pytest.raises(SystemExit):
        run_eval.main()
    run_with_model.header = before_first_call[0] if before_first_call else ""
    run_with_model.out = capsys.readouterr().out
    return calls, json.loads(target.read_text(encoding="utf-8"))


def test_model_and_effort_flags_reach_every_call_and_the_record(monkeypatch, capsys, tmp_path):
    calls, data = run_with_model(monkeypatch, capsys, tmp_path,
                                 ["--model", "claude-haiku-5-5", "--effort", "low"])
    assert len(calls) == 20
    assert all(c["model"] == "claude-haiku-5-5" and c["output_config"] == {"effort": "low"} for c in calls)
    assert all("fallbacks" not in c for c in calls)
    assert data["model"] == "claude-haiku-5-5" and data["effort"] == "low" and data["fallbacks"] is False
    assert "模型 claude-haiku-5-5｜effort low" in run_with_model.header  # shown before paying
    assert all(r["served_model"] == "claude-haiku-5-5" and not r["fallback"] for r in data["samples"])


def test_env_model_setting_does_not_change_what_is_evaluated(monkeypatch, capsys, tmp_path):
    """Codex: setting CLAUDE_MODEL in .env must not silently change the paid model."""
    monkeypatch.setenv("CLAUDE_MODEL", "claude-haiku-5-5")
    calls, data = run_with_model(monkeypatch, capsys, tmp_path, [])
    assert all(c["model"] == "claude-opus-5-5" and c["fallbacks"] == "default" for c in calls)
    assert data["model"] == "claude-opus-5-5" and data["fallbacks"] is True


def test_unknown_effort_is_rejected_before_any_paid_call(monkeypatch, tmp_path):
    calls, _ = no_paid_calls(monkeypatch, [str(SAMPLES), "--effort", "ultra"])
    assert calls == []



def test_fallback_answers_are_recorded_per_sample_and_counted(monkeypatch, capsys, tmp_path):
    """Codex: a refusal rescued by the fallback model must not pass as the requested model."""
    calls, data = run_with_model(monkeypatch, capsys, tmp_path, ["--model", "claude-sonnet-5-5"],
                                 fallback_ids={3, 7})
    rows = {r["id"]: r for r in data["samples"]}
    assert rows[3]["fallback"] and rows[3]["served_model"] == "claude-opus-4-8"
    assert not rows[1]["fallback"] and rows[1]["served_model"] == "claude-sonnet-5-5"
    assert data["fallback_count"] == 2 and data["fallbacks"] is True
    assert "其中 2 題由備援模型作答" in run_with_model.out


def test_no_fallback_flag_measures_the_model_alone(monkeypatch, capsys, tmp_path):
    calls, data = run_with_model(monkeypatch, capsys, tmp_path,
                                 ["--model", "claude-opus-5-5", "--no-fallback"])
    assert all("fallbacks" not in c and "betas" not in c for c in calls)
    assert data["fallbacks"] is False and "備援模型：無" in run_with_model.header
