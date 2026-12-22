"""Accuracy check for the extractor on eval/samples.jsonl.

Reference time is fixed at 2026-12-16 10:00 (Wed, Asia/Taipei) so expected answers stay valid.
Calls the Claude API once per sample (costs money).

Usage: python eval/run_eval.py [samples.jsonl] [--model M] [--effort E] [--no-fallback]
                              [--out results.json] [--force]

The model and effort come only from --model/--effort (defaults: ClaudeExtractor's), never from
.env, and are printed before the first paid call so the run being paid for is visible (the run
starts right away; it does not wait for confirmation). Each sample records the model that
actually answered and whether a server-side fallback ran; --no-fallback measures the model alone.

Samples with a "note" field (e.g. #5, whose weekday contradicts its date) are scored as usual
and also listed separately, so a pass there is not read as handling the contradiction.
--out writes per-sample results (no API keys); use it to keep a record of a paid run.
It refuses to overwrite an existing file unless --force is given, never accepts the samples file,
and replaces the target only after the full result is written. If the result cannot be put in
place, it stays in a temp file next to the target and its path is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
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


def prepare_out(out: str, samples_path: Path, force: bool) -> Path:
    """Check the result file before any paid call, without touching existing files."""
    out_path = Path(out)
    if out_path.exists() and out_path.resolve() == samples_path.resolve():
        raise SystemExit("--out 不能指向樣本檔。")
    if out_path.is_dir():
        raise SystemExit(f"--out 是資料夾：{out_path}")
    if out_path.exists() and not force:
        raise SystemExit(f"{out_path} 已存在。換一個檔名，或加上 --force 覆寫。")
    if out_path.exists() and not os.access(out_path, os.W_OK):
        raise SystemExit(f"{out_path} 是唯讀檔案，無法覆寫。")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, probe = tempfile.mkstemp(dir=out_path.parent, prefix=".probe-", suffix=".tmp")
    os.close(fd)
    os.remove(probe)
    return out_path


def write_atomic(path: Path, text: str, *, force: bool) -> None:
    """Write to a temp file, then move it into place. Without force the move fails if the target
    appeared meanwhile (another run), so an earlier result is never replaced. A failed move keeps
    the finished result in the temp file instead of deleting it."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    except BaseException:
        os.remove(tmp)  # nothing complete to keep
        raise
    try:
        _commit(tmp, path, force)
    except OSError as e:
        raise SystemExit(f"無法寫入 {path}（{type(e).__name__}）。完整結果保留在：{tmp}") from e


def _commit(tmp: str, path: Path, force: bool) -> None:
    if force:
        os.replace(tmp, path)
    elif os.name == "nt":
        os.rename(tmp, path)  # Windows: fails with FileExistsError if path exists
    else:
        os.link(tmp, path)  # POSIX: fails if path exists, unlike rename
        os.remove(tmp)


def main() -> None:
    from flowmind.extractor import ClaudeExtractor

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("samples", nargs="?", default=str(Path(__file__).with_name("samples.jsonl")))
    parser.add_argument("--model", default="claude-haiku-5-5", help="Claude model id to evaluate")
    parser.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--no-fallback", action="store_true",
                        help="do not request server-side refusal fallbacks (measure the model alone)")
    parser.add_argument("--out", help="write per-sample results as JSON")
    parser.add_argument("--force", action="store_true", help="allow --out to replace an existing file")
    args = parser.parse_args(sys.argv[1:])

    samples_path = Path(args.samples)
    samples = load_samples(samples_path)
    out_path = prepare_out(args.out, samples_path, args.force) if args.out else None  # before paying
    extractor = ClaudeExtractor(model=args.model, effort=args.effort, fallbacks=not args.no_fallback)
    fallback = "有" if extractor.uses_fallback else "無"
    print(f"模型 {args.model}｜effort {args.effort}｜拒答時自動改用備援模型：{fallback}｜共 {len(samples)} 題")
    correct, rows = 0, []
    for s in samples:
        started = time.perf_counter()
        served, used_fallback = "", False
        try:
            result = extractor.extract(s["text"], REFERENCE_NOW)
        except Exception as e:  # API error: count as wrong, keep going so the paid run is not lost
            result = None
            ok, got = False, f"呼叫失敗（{type(e).__name__}）"
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        if result is not None:
            served, used_fallback = result.served_model, result.used_fallback
            ok, got = score(s, result.draft)
            if result.failed:  # provider failure never counts as a correct answer
                ok, got = False, f"辨識失敗（{result.reason}）"
            elif result.draft is None and result.claimed_event:  # unusable date is not "no event"
                ok, got = False, "判定為行程但日期無法使用"
        correct += ok
        rows.append({"id": s["id"], "ok": bool(ok), "expected": s.get("start", "無行程"), "got": got,
                     "ms": elapsed_ms, "note": s.get("note", ""), "served_model": served,
                     "fallback": used_fallback})
        mark = f"｜備援作答：{served or '未知模型'}" if used_fallback else ""
        print(f"{'✓' if ok else '✗'} #{s['id']:>2} {s['text']}\n     預期 {s.get('start', '無行程')}｜得到 {got}{mark}")

    rate = correct / len(samples)
    passed = rate >= PASS_RATE
    print(f"\n正確 {correct}/{len(samples)}（{rate:.0%}），門檻 {PASS_RATE:.0%}：{'通過' if passed else '未通過'}")
    for r in rows:
        if r["note"]:
            print(f"另列 #{r['id']}：{'✓' if r['ok'] else '✗'}（{r['note']}）")
    times = [r["ms"] for r in rows]
    print(f"辨識耗時：中位數 {statistics.median(times)} ms，最長 {max(times)} ms")
    fallback_count = sum(r["fallback"] for r in rows)
    if fallback_count:
        print(f"其中 {fallback_count} 題由備援模型作答，正確率包含備援效果。")
    if out_path:
        write_atomic(out_path, force=args.force, text=json.dumps({
            "reference_now": REFERENCE_NOW.isoformat(), "model": extractor.model,
            "effort": extractor.effort, "fallbacks": extractor.uses_fallback,
            "fallback_count": fallback_count, "correct": correct, "total": len(samples),
            "passed": passed, "samples": rows}, ensure_ascii=False, indent=2))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
