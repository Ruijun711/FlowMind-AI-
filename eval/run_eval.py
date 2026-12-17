"""Accuracy check for the extractor on eval/samples.jsonl.

Reference time is fixed at 2026-12-16 10:00 (Wed, Asia/Taipei) so expected answers stay valid.
Calls the Claude API once per sample (costs money).

Usage: python eval/run_eval.py [samples.jsonl]
"""

from __future__ import annotations

import json
import sys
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

    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("samples.jsonl")
    samples = load_samples(path)
    extractor = ClaudeExtractor()
    correct = 0
    for s in samples:
        result = extractor.extract(s["text"], REFERENCE_NOW)
        ok, got = score(s, result.draft)
        if result.failed:  # provider failure never counts as a correct answer
            ok, got = False, f"辨識失敗（{result.reason}）"
        elif result.draft is None and result.claimed_event:  # unusable date is not "no event"
            ok, got = False, "判定為行程但日期無法使用"
        correct += ok
        print(f"{'✓' if ok else '✗'} #{s['id']:>2} {s['text']}\n     預期 {s.get('start', '無行程')}｜得到 {got}")
    rate = correct / len(samples)
    print(f"\n正確 {correct}/{len(samples)}（{rate:.0%}），門檻 {PASS_RATE:.0%}：{'通過' if rate >= PASS_RATE else '未通過'}")
    sys.exit(0 if rate >= PASS_RATE else 1)


if __name__ == "__main__":
    main()
