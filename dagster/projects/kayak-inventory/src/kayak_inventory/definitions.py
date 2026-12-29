"""Follow a store's stock count from its CSV export to the assistant's search result."""

import csv
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import dagster as dg

EXPORT_POLICY = dg.FreshnessPolicy.time_window(fail_window=timedelta(minutes=15))


class Store(dg.ConfigurableResource):
    directory: str = ".kayak"
    # The walkthrough advances this clock without making the reader wait.
    clock: str = "2026-06-01T09:00:00+00:00"

    @property
    def export(self) -> Path:
        return Path(self.directory) / "inventory.csv"

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(Path(self.directory) / "store.db")
        db.row_factory = sqlite3.Row
        return db


class Delivery(dg.Config):
    on_hand: int = 1


@dg.asset(freshness_policy=EXPORT_POLICY)
def store_export(store: Store, config: Delivery) -> dg.MaterializeResult:
    """Simulate a new file arriving. Only run this asset on delivery."""
    store.export.parent.mkdir(parents=True, exist_ok=True)
    with store.export.open("w", newline="", encoding="utf-8") as out:
        rows = csv.writer(out)
        rows.writerow(["product", "aisle", "on_hand", "counted_at"])
        rows.writerow(["Touring kayak", 12, config.on_hand, store.clock])
    return dg.MaterializeResult(metadata={"counted_at": store.clock})


@dg.asset(deps=[store_export])
def inventory_table(store: Store) -> dg.MaterializeResult:
    """The website and mobile app read this table. A rebuild preserves counted_at."""
    with store.export.open(newline="", encoding="utf-8") as source:
        row = next(csv.DictReader(source))
    with closing(store.connect()) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS inventory (
            product TEXT PRIMARY KEY, aisle INTEGER, on_hand INTEGER,
            counted_at TEXT, built_at TEXT
        )""")
        db.execute(
            """INSERT OR REPLACE INTO inventory VALUES
            (:product, :aisle, :on_hand, :counted_at, :built_at)""",
            {**row, "built_at": store.clock},
        )
    return dg.MaterializeResult(
        metadata={"counted_at": row["counted_at"], "built_at": store.clock}
    )


@dg.asset(deps=[inventory_table])
def product_search_index(store: Store) -> dg.MaterializeResult:
    """Keep the source timestamp with the text the assistant can retrieve."""
    with closing(store.connect()) as db, db:
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS products USING fts5(
            product, aisle UNINDEXED, on_hand UNINDEXED, counted_at UNINDEXED,
            built_at UNINDEXED
        )""")
        db.execute("DELETE FROM products")
        db.execute("""INSERT INTO products
                      SELECT product, aisle, on_hand, counted_at, built_at FROM inventory""")
    return dg.MaterializeResult(metadata={"indexed_at": store.clock})


def find_kayak(store: Store) -> sqlite3.Row | None:
    with closing(store.connect()) as db:
        return db.execute(
            "SELECT * FROM products WHERE products MATCH ?", ("kayak",)
        ).fetchone()


def current_count(counted_at: str | None, now: datetime) -> bool:
    """Use the age of the source count, even if the index was just rebuilt."""
    if not counted_at:
        return False
    try:
        count_time = datetime.fromisoformat(counted_at)
    except ValueError:
        return False
    if count_time.tzinfo is None or now.tzinfo is None:
        return False
    return timedelta(0) <= now - count_time < EXPORT_POLICY.fail_window.to_timedelta()


@dg.asset_check(asset=product_search_index)
def recent_stock_count(store: Store) -> dg.AssetCheckResult:
    """Check the indexed count on the demo clock using the policy's 15-minute window."""
    row = find_kayak(store)
    counted_at = row["counted_at"] if row else None
    return dg.AssetCheckResult(
        passed=current_count(counted_at, datetime.fromisoformat(store.clock)),
        metadata={"counted_at": counted_at, "checked_at": store.clock},
    )


ASSETS = [store_export, inventory_table, product_search_index]
defs = dg.Definitions(
    assets=ASSETS, asset_checks=[recent_stock_count], resources={"store": Store()}
)
