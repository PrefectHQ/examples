"""Synthetic usage data and churn outcomes for the demo.

Churn depends on the features, so the models in pipeline.py learn something
real: accounts with little usage per seat and many support tickets churn
more. Each day's outcomes are drawn with a different seed and a small shift,
which is what makes the metrics artifact move from day to day.
"""

from __future__ import annotations

import math
import random

SEGMENTS = ["self-serve", "mid-market", "enterprise"]
ACCOUNTS = 3000

# How likely each segment is to churn at all, before usage is considered.
_SEGMENT_BASE = {"self-serve": -0.6, "mid-market": -1.4, "enterprise": -2.0}


def generate_events(days: int) -> list[dict]:
    """One row of usage per account over the last `days` days."""
    rng = random.Random(days)
    rows = []
    for i in range(ACCOUNTS):
        segment = SEGMENTS[i % len(SEGMENTS)]
        seats = rng.randint(1, 20) * (1 if segment == "self-serve" else 10)
        rows.append(
            {
                "account": f"acct-{i:05d}",
                "segment": segment,
                "seats": seats,
                "sessions": rng.randint(0, seats * days // 3 + 5),
                "support_tickets": rng.choices(
                    range(8), weights=[30, 20, 15, 10, 8, 7, 6, 4]
                )[0],
                "days_since_login": rng.randint(0, days),
            }
        )
    return rows


def churn_outcomes(segment: str, as_of: int, days: int = 30) -> dict[str, bool]:
    """Whether each account in a segment churned, as known on day `as_of`."""
    rng = random.Random(f"{segment}-{as_of}")
    shift = rng.uniform(-0.3, 0.3)  # each day's cohort churns a bit differently
    outcomes = {}
    for row in generate_events(days):
        if row["segment"] != segment:
            continue
        usage = row["sessions"] / (row["seats"] * days)
        logit = (
            _SEGMENT_BASE[segment]
            + shift
            - 2.5 * usage
            + 0.35 * row["support_tickets"]
            + 0.04 * row["days_since_login"]
            - 1.0
        )
        outcomes[row["account"]] = rng.random() < 1 / (1 + math.exp(-logit))
    return outcomes
