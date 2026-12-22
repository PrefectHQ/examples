"""Run the trial policy example locally. No model or API key required."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trial_policy.experiment import run, verify
from trial_policy.policy import HANDOFF


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--days", type=int, default=14, help="New trial length in days (default 14)"
    )
    mode.add_argument(
        "--replay",
        action="store_true",
        help="Print the original Claude exchange from disk",
    )
    args = parser.parse_args()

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
