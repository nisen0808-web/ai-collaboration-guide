"""Time only the synthetic mailbox calls, with no accounts or network.

python -I -B benchmark_offline.py --runs 7 > before.json
python -I -B benchmark_offline.py --runs 7 --baseline before.json

Compare runs on the same machine. Changes above 10% produce a warning only.
"""
import argparse
import json
import math
from pathlib import Path
import platform
import statistics
import sys


SCENARIO = "mailbox-2-4-8-v1"


def baseline_times(path, sizes):
    """Read a prior JSON report as data. Never import the previous checkout."""
    report = json.loads(path.read_bytes())
    if not isinstance(report, dict) or report.get("scenario") != SCENARIO:
        raise ValueError("expected a matching mailbox benchmark report")
    medians = {}
    for hops in sizes:
        value = report["mailbox"][str(hops)]["median_ms"]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("expected positive, finite median_ms values")
        medians[hops] = value
    return medians


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=7, help="measured samples per size (1-31, default 7)")
    parser.add_argument("--baseline", type=Path, help="earlier JSON report for optional timing warnings")
    args = parser.parse_args()
    if not 1 <= args.runs <= 31:
        parser.error("--runs must be between 1 and 31")

    sys.path.insert(0, str(Path(__file__).resolve().parent / "core"))
    import test_performance_budget as budget

    try:
        before = baseline_times(args.baseline, budget.READ_LIMITS) if args.baseline else {}
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        parser.error(f"invalid --baseline ({exc})")
    results = {}
    for hops in budget.READ_LIMITS:
        budget.mail_sample(hops)  # One unmeasured warm-up for this size.
        samples = [budget.mail_sample(hops) for _ in range(args.runs)]
        ms = statistics.median(s["ms"] for s in samples)
        row = dict(median_ms=round(ms, 4), max_reads=max(s["reads"] for s in samples),
                   sent=samples[0]["sent"])
        if before:
            change = 100 * (ms / before[hops] - 1)
            row["change_pct"] = round(change, 2)
            if change > 10:
                print(f"Warning: {hops} messages took {change:.1f}% longer than baseline.", file=sys.stderr)
        results[str(hops)] = row
    print(json.dumps(dict(scenario=SCENARIO, system=platform.system(), python=platform.python_version(),
                          warmup=1, runs=args.runs, mailbox=results,
                          template_utf8_bytes=budget.template_sizes(),
                          discussion_submissions=dict(same=budget.discussion_submits(agree=True),
                                                      different=budget.discussion_submits(agree=False),
                                                      forced=budget.discussion_submits(agree=True, force=True))),
                     indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
