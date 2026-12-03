"""Seed or backfill the churn labels that train_model reads.

python labels.py --all-but enterprise   # enterprise backfill hasn't landed
python labels.py enterprise             # the backfill lands
python labels.py --as-of 2 self-serve mid-market enterprise  # next day's outcomes
"""

from __future__ import annotations

import argparse
import json
import random

from pipeline import SEGMENTS, STATE_DIR


def write_labels(segment: str, as_of: int = 1) -> None:
    # A different seed per day stands in for new churn outcomes arriving.
    rng = random.Random(f"{segment}-{as_of}")
    accounts = [
        f"acct-{i:04d}" for i in range(600) if SEGMENTS[i % len(SEGMENTS)] == segment
    ]
    path = STATE_DIR / "labels" / f"{segment}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({a: rng.random() < 0.2 for a in accounts}))
    print(f"wrote {len(accounts)} churn labels for {segment} (as of day {as_of})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("segments", nargs="*", help="segments to backfill")
    parser.add_argument(
        "--all-but", nargs="*", default=None, help="seed every segment except these"
    )
    parser.add_argument(
        "--as-of", type=int, default=1, help="which day's outcomes to write"
    )
    args = parser.parse_args()
    targets = (
        [s for s in SEGMENTS if s not in args.all_but]
        if args.all_but is not None
        else args.segments
    )
    for segment in targets:
        write_labels(segment, args.as_of)
