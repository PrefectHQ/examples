"""Run the trial policy example locally. No model or API key required."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trial_policy.experiment import compare_guards, run, verify
from trial_policy.markdown import compare_policies, read_policy
from trial_policy.policy import HANDOFF, format_days


def show_comparison():
    def display(days):
        return "Ask support" if days is None else format_days(days)

    print("The trial stays at 14 days. The refund window changes from 7 to 5 days.")
    with TemporaryDirectory(prefix="trial-policy-") as work:
        rows = compare_guards(Path(work))
    print()
    print(f"{'Step':<17}{'Question':<17}{'Whole index':<16}Per page")
    for stage, topic, whole, scoped in rows:
        print(f"{stage:<17}{topic:<17}{display(whole):<16}{display(scoped)}")


def show_policies(indexed, current):
    with TemporaryDirectory(prefix="trial-policy-") as work:
        rows = compare_policies(Path(work), indexed, current)
    print("How long is the free trial?")
    print(f"{'Step':<18}{'In index':<15}{'App answer':<15}Dagster check")
    for step, published, answer, check in rows:
        value = format_days(published) if published is not None else "No index"
        reply = format_days(answer) if answer is not None else "Ask support"
        print(f"{step:<18}{value:<15}{reply:<15}{check}")
    if rows[0][-1] == "Old copy blocked":
        print("The old copy had no clear trial length, so the initial index was empty.")
    if rows[-1][-1] == "Blocked":
        print(
            "Publication blocked. Put one trial length on its own line, like 'Free trial: N days'."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--days", type=int, default=14, help="New trial length in days (default 14)"
    )
    mode.add_argument(
        "--compare-guards",
        action="store_true",
        help="Compare whole-index and per-page checks when only refunds change",
    )
    mode.add_argument(
        "--replay",
        action="store_true",
        help="Print the original Claude exchange from disk",
    )
    mode.add_argument(
        "--compare-policies",
        metavar=("INDEXED.md", "CURRENT.md"),
        nargs=2,
        type=Path,
        help="Compare a previously indexed trial policy with the current Markdown file",
    )
    args = parser.parse_args()

    if args.compare_policies:
        try:
            indexed, current = map(read_policy, args.compare_policies)
        except ValueError as exc:
            parser.error(str(exc))
        show_policies(indexed, current)
        return

    if args.compare_guards:
        show_comparison()
        return

    if args.replay:
        recording = Path(__file__).parent / "results" / "trace.json"
        trace = json.loads(recording.read_text(encoding="utf-8"))
        print("Recorded Claude answers. No pipeline or model calls.")
    else:
        if args.days < 1 or args.days == 30:
            parser.error(
                "Choose a positive trial length different from the original 30 days."
            )
        print("Running Dagster locally. Answers come from the indexed text.")
        with TemporaryDirectory(prefix="trial-policy-") as work:
            trace = run(Path(work), trial_days=args.days)

    errors = verify(trace, trial_days=args.days)
    if errors:
        raise SystemExit(f"Unexpected results: {errors}")

    print(trace["question"])
    print()
    steps = [
        "Original policy",
        "Missed refresh",
        "Broken import",
        "Guard enabled",
        "Repaired import",
    ]
    if args.replay:
        for step, row in zip(steps, trace["records"], strict=True):
            print(step)
            print(row["answer"], end="\n\n")
        return

    print("Step                 Policy   Index   Check        Answer")
    for step, row in zip(steps, trace["records"], strict=True):
        answer = "Ask support" if row["answer"] == HANDOFF else row["answer"]
        print(
            f"{step:<20} {row['source_days']:>3}d     {row['index_days']:>3}d   "
            f"{row['check']:<12} {answer}"
        )
    print()
    print("Dagster blocked the bad import. The old index still said 30 days.")
    print(
        "The app checked the source version before answering and caught the mismatch."
    )


if __name__ == "__main__":
    main()
