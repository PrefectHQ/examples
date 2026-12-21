import argparse
from datetime import date, timedelta

from prefect import flow

from .flows import daily_orders


@flow(name="backfill-orders")
def backfill(start: date, end: date) -> dict[str, int]:
    if end < start:
        raise ValueError("End date must be on or after start date")
    counts = {}
    day = start
    while day <= end:
        counts[day.isoformat()] = daily_orders(report_date=day)
        day += timedelta(days=1)
    return counts


def main():
    parser = argparse.ArgumentParser(
        description="Recompute an inclusive range of order dates."
    )
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", type=date.fromisoformat)
    args = parser.parse_args()
    print(backfill(args.start, args.end))
