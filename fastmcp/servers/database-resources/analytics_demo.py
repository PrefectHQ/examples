import argparse
import asyncio
import json
import os
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Literal

import duckdb

from fastmcp import Client, FastMCP

SEED = Path(__file__).with_name("events.sql")
REMOTE = "md:fastmcp_checkout"


def build_analytics(db: duckdb.DuckDBPyConnection) -> FastMCP:
    mcp = FastMCP("Checkout analytics")
    # A new cursor loses the database selected on the MotherDuck connection.
    lock = Lock()

    @mcp.resource("analytics://daily/{outcome}", mime_type="application/json")
    def daily(outcome: Literal["paid", "failed"]) -> dict:
        """Daily checkout counts for March 2026."""
        with lock:
            rows = db.execute(
                """
                SELECT event_day, count(*) FROM checkout_events
                WHERE outcome = ? AND event_day BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'
                GROUP BY event_day ORDER BY event_day
                """,
                [outcome],
            ).fetchall()
        return {day.isoformat(): count for day, count in rows}

    @mcp.tool
    def by_device(day: date, outcome: Literal["paid", "failed"]) -> dict:
        """Count checkouts by device for one day and outcome."""
        with lock:
            rows = db.execute(
                """
                SELECT device, count(*) FROM checkout_events
                WHERE event_day = ? AND outcome = ? AND device IN ('mobile', 'desktop')
                GROUP BY device ORDER BY device
                """,
                [day, outcome],
            ).fetchall()
        return dict(rows)

    return mcp


async def investigate(db: duckdb.DuckDBPyConnection) -> None:
    async with Client(build_analytics(db)) as client:
        result = await client.read_resource("analytics://daily/failed")
        counts = json.loads(result[0].text)
        peak = max(counts, key=counts.get)
        print(f"DuckDB {duckdb.__version__}, {len(counts)} days, peak {peak}")
        for day in ("2026-03-13", peak):
            args = {"day": day, "outcome": "failed"}
            devices = (await client.call_tool("by_device", args)).data
            print(f"{day}: {counts[day]} failures, {devices}")
            if sum(devices.values()) != counts[day]:
                raise RuntimeError(f"{day}: device counts do not add up to the total")
        if peak != "2026-03-14" or counts[peak] != 2400:
            raise RuntimeError(f"unexpected peak: {peak} with {counts[peak]} failures")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--motherduck", action="store_true")
    args = parser.parse_args()
    if args.motherduck:
        if not os.getenv("motherduck_token"):
            parser.error("Set motherduck_token to a read-only MotherDuck token.")
        with duckdb.connect(REMOTE) as db:
            asyncio.run(investigate(db))
        return

    with TemporaryDirectory() as directory:
        path = Path(directory) / "events.duckdb"
        with duckdb.connect(str(path)) as db:
            db.execute(SEED.read_text())
        with duckdb.connect(str(path), read_only=True) as db:
            asyncio.run(investigate(db))


if __name__ == "__main__":
    main()
