"""Compare the last Airflow data interval with the first daily Dagster partition."""

import argparse
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Literal, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import dagster as dg


class Result(NamedTuple):
    status: Literal["continuous", "gap", "overlap"]
    start: datetime
    end: datetime

    def __str__(self) -> str:
        if self.status == "continuous":
            return f"Continuous coverage at {self.start.isoformat()}"
        return (
            f"{self.status.capitalize()} of {self.end - self.start} "
            f"from {self.start.isoformat()} to {self.end.isoformat()}"
        )


def as_utc(window: dg.TimeWindow) -> dg.TimeWindow:
    if window.start.utcoffset() is None or window.end.utcoffset() is None:
        raise ValueError("Include a UTC offset or Z on both interval timestamps.")
    # Two consecutive local midnights with the same tzinfo subtract to 24
    # hours even when the clocks change. Compare the instants in UTC.
    start = window.start.astimezone(UTC)
    end = window.end.astimezone(UTC)
    if start >= end:
        raise ValueError("Each interval must end after it starts.")
    return dg.TimeWindow(start, end)


def compare(airflow: dg.TimeWindow, dagster: dg.TimeWindow) -> Result:
    """Find uncovered or repeated time between two start-inclusive, end-exclusive windows."""
    last = as_utc(airflow)
    first = as_utc(dagster)
    if first.end <= last.start:
        raise ValueError("The entire Dagster partition precedes the Airflow interval.")
    if first.start > last.end:
        return Result("gap", last.end, first.start)
    if first.start < last.end:
        return Result("overlap", max(last.start, first.start), min(last.end, first.end))
    return Result("continuous", last.end, first.start)


def daily_partition(key: str, zone: str) -> dg.TimeWindow:
    """Resolve the partition using Dagster's local midnight boundaries."""
    if date.fromisoformat(key).isoformat() != key:
        raise ValueError("Use YYYY-MM-DD for the Dagster partition key.")
    ZoneInfo(zone)  # Validate the IANA name before constructing the definition.
    partitions = dg.DailyPartitionsDefinition(start_date=key, timezone=zone)
    window = partitions.time_window_for_partition_key(key)
    if window.start.date().isoformat() != key:
        raise ValueError(f"{key} has no daily partition in {zone}.")
    return window


def preview_backfill(result: Result, zone: ZoneInfo) -> Iterator[str]:
    """List uncovered local days without launching a backfill."""
    if result.status != "gap":
        yield "No gap to backfill."
        return

    cursor = result.start
    while cursor < result.end:
        key = cursor.astimezone(zone).date().isoformat()
        day = as_utc(daily_partition(key, zone.key))
        if not day.start <= cursor < day.end:
            raise ValueError(
                f"Could not resolve the daily boundary for {key} in {zone}."
            )

        end = min(day.end, result.end)
        if cursor == day.start and end == day.end:
            yield f"{key}  Backfill candidate (full day missing)"
        else:
            start_local = cursor.astimezone(zone).isoformat()
            end_local = end.astimezone(zone).isoformat()
            yield f"{key}  Manual review (missing {start_local} to {end_local})"
        # Advance to the actual partition boundary, even on 23- or 25-hour days.
        cursor = end


def describe(label: str, window: dg.TimeWindow, zone: ZoneInfo) -> str:
    """Show both schedules on the same local clock, with real elapsed time."""
    utc = as_utc(window)
    start = utc.start.astimezone(zone)
    end = utc.end.astimezone(zone)
    change = ", UTC offset changed" if start.utcoffset() != end.utcoffset() else ""
    return (
        f"{label} in {zone}: {start.isoformat()} to {end.isoformat()} "
        f"({utc.end - utc.start} elapsed{change})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--airflow-start", required=True, help="data_interval_start with offset"
    )
    parser.add_argument(
        "--airflow-end", required=True, help="data_interval_end with offset"
    )
    parser.add_argument(
        "--dagster-key", required=True, help="First daily partition, YYYY-MM-DD"
    )
    parser.add_argument(
        "--dagster-zone", required=True, help="IANA zone, e.g. America/New_York"
    )
    parser.add_argument(
        "--preview-backfill",
        action="store_true",
        help="List fully missing daily partition keys and partial days to review. No runs are launched.",
    )
    args = parser.parse_args(argv)
    try:
        airflow = dg.TimeWindow(
            datetime.fromisoformat(args.airflow_start),
            datetime.fromisoformat(args.airflow_end),
        )
        dagster = daily_partition(args.dagster_key, args.dagster_zone)
        result = compare(airflow, dagster)
        zone = ZoneInfo(args.dagster_zone)
        print(describe("Airflow", airflow, zone))
        print(describe("Dagster", dagster, zone))
        print(result)
        if args.preview_backfill:
            print(f"Backfill preview ({zone}, read-only)")
            for line in preview_backfill(result, zone):
                print(line)
    except ZoneInfoNotFoundError:
        parser.error(f"Unknown time zone: {args.dagster_zone}")
    except (ValueError, OverflowError) as exc:
        parser.error(str(exc))

    return 0 if result.status == "continuous" else 1


if __name__ == "__main__":
    raise SystemExit(main())
