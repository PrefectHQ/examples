"""Run the kayak inventory walkthrough locally with a simulated clock."""

from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Row
from tempfile import TemporaryDirectory

from kayak_inventory.definitions import (
    ASSETS,
    Delivery,
    Store,
    current_count,
    find_kayak,
    inventory_table,
    product_search_index,
    recent_stock_count,
)

import dagster as dg

CALL_STORE = "Call the store before driving over."


def availability(row: Row) -> str:
    if row["on_hand"] == 0:
        return "Out of stock."
    return f"{row['on_hand']} left in aisle {row['aisle']}."


def answer(row: Row | None, now: datetime) -> str:
    # A shopper can ask long after the last successful check.
    if row is None or not current_count(row["counted_at"], now):
        return CALL_STORE
    return availability(row)


def at(hour: int, minute: int) -> datetime:
    return datetime(2026, 6, 1, hour, minute, tzinfo=UTC)


def rebuild(
    directory: Path, now: datetime, *, delivery: int | None = None
) -> tuple[Row, bool]:
    """Without a delivery, rerun only the table, search index and check."""
    store = Store(directory=str(directory), clock=now.isoformat())
    selection = [inventory_table, product_search_index]
    ops = {}
    if delivery is not None:
        selection = ASSETS
        ops["store_export"] = Delivery(on_hand=delivery)
    result = dg.materialize(
        [*ASSETS, recent_stock_count],
        selection=selection,
        resources={"store": store},
        run_config=dg.RunConfig(
            ops=ops, loggers={"console": {"config": {"log_level": "CRITICAL"}}}
        ),
    )
    (check,) = result.get_asset_check_evaluations()
    row = find_kayak(store)
    if row is None:
        raise RuntimeError("The demo expects the kayak to be in the search index.")
    return row, check.passed


def main():
    with TemporaryDirectory(prefix="kayak-") as work:
        root = Path(work)
        stock = 1
        first, initial_ok = rebuild(root, at(9, 0), delivery=stock)
        print("09:00  Store sends its count. " + answer(first, at(9, 0)))

        stock -= 1  # The sale reaches the register, but the next export never arrives.
        print("09:07  Last kayak sold. The inventory feed goes offline.")
        print("09:15  No new file. " + answer(first, at(9, 15)))

        old, stale_ok = rebuild(root, at(10, 29))
        counted = datetime.fromisoformat(old["counted_at"])
        built = datetime.fromisoformat(old["built_at"])
        age = (built - counted).total_seconds() / 60
        print(f"{built:%H:%M}  Table and index rebuilt from the {counted:%H:%M} count.")
        print(
            f"       Dagster stock check  {'PASS' if stale_ok else 'FAIL'} (count is {age:g} minutes old)"
        )
        print("10:30  Unchecked answer     " + availability(old))
        print("       Checked answer       " + answer(old, at(10, 30)))

        latest, restored_ok = rebuild(root, at(10, 31), delivery=stock)
        print("10:31  Delivery resumes. " + answer(latest, at(10, 31)))

        if (initial_ok, stale_ok, restored_ok) != (True, False, True):
            raise RuntimeError(
                "Expected the stock check to fail only during the outage."
            )
        if old["on_hand"] != 1 or counted != at(9, 0) or built != at(10, 29):
            raise RuntimeError("Expected the rebuild to reuse the original count.")
        if (
            answer(old, at(10, 30)) != CALL_STORE
            or answer(latest, at(10, 31)) != "Out of stock."
        ):
            raise RuntimeError("Unexpected availability during or after the outage.")


if __name__ == "__main__":
    main()
