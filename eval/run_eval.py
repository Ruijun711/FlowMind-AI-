"""Accuracy check for the extractor on eval/samples.jsonl.

Reference time is fixed at 2026-12-16 10:00 (Wed, Asia/Taipei) so expected answers stay valid.
Calls the Claude API once per sample (costs money).

Usage: python eval/run_eval.py [samples.jsonl] [--out results.json]

Samples with a "note" field (e.g. #5, whose weekday contradicts its date) are scored as usual
and also listed separately, so a pass there is not read as handling the contradiction.
--out writes per-sample results (no API keys); use it to keep a record of a paid run.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flowmind.models import TAIPEI, EventDraft  # noqa: E402

REFERENCE_NOW = datetime(2026, 12, 16, 10, 0, tzinfo=TAIPEI)
PASS_RATE = 0.9


def score(expected: dict, draft: EventDraft | None) -> tuple[bool, str]:
    """Correct = same is_event, and for events the same date + start time (or all-day)."""
    if not expected["is_event"]:
        return draft is None, "無行程" if draft is None else f"誤判為行程 {draft.start}"
    if draft is None:
        return False, "漏判（沒抓到行程）"
    if expected["all_day"]:
        ok = draft.all_day and draft.start == expected["start"]
    else:
        got = draft.start[:16] if not draft.all_day else draft.start
        ok = (not draft.all_day) and got == expected["start"]
    return ok, draft.start


def load_samples(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> None:
    from flowmind.extractor import ClaudeExtractor

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("samples", nargs="?", default=str(Path(__file__).with_name("samples.jsonl")))
    parser.add_argument("--out", help="write per-sample results as JSON")
    args = parser.parse_args(sys.argv[1:])

    samples = load_samples(Path(args.samples))
    out_path = Path(args.out) if args.out else None
    if out_path:  # fail before any paid call, not after
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("", encoding="utf-8")
    extractor = ClaudeExtractor()
    correct, rows = 0, []
    for s in samples:
        started = time.perf_counter()
        try:
            result = extractor.extract(s["text"], REFERENCE_NOW)
        except Exception as e:  # API error: count as wrong, keep going so the paid run is not lost
            result = None
            ok, got = False, f"呼叫失敗（{type(e).__name__}）"
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        if result is not None:
            ok, got = score(s, result.draft)
            if result.failed:  # provider failure never counts as a correct answer
                ok, got = False, f"辨識失敗（{result.reason}）"
            elif result.draft is None and result.claimed_event:  # unusable date is not "no event"
                ok, got = False, "判定為行程但日期無法使用"
        correct += ok
        rows.append({"id": s["id"], "ok": bool(ok), "expected": s.get("start", "無行程"), "got": got,
                     "ms": elapsed_ms, "note": s.get("note", "")})
        print(f"{'✓' if ok else '✗'} #{s['id']:>2} {s['text']}\n     預期 {s.get('start', '無行程')}｜得到 {got}")

    rate = correct / len(samples)
    passed = rate >= PASS_RATE
    print(f"\n正確 {correct}/{len(samples)}（{rate:.0%}），門檻 {PASS_RATE:.0%}：{'通過' if passed else '未通過'}")
    for r in rows:
        if r["note"]:
            print(f"另列 #{r['id']}：{'✓' if r['ok'] else '✗'}（{r['note']}）")
    times = [r["ms"] for r in rows]
    print(f"辨識耗時：中位數 {statistics.median(times)} ms，最長 {max(times)} ms")
    if out_path:
        out_path.write_text(json.dumps({
            "reference_now": REFERENCE_NOW.isoformat(), "model": extractor.model,
            "effort": extractor.effort, "correct": correct, "total": len(samples),
            "passed": passed, "samples": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
