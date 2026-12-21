import asyncio
import json
import platform
import sqlite3
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from server import build_server, connect

from fastmcp import Client


def seed(path: Path) -> None:
    rng = Random(42)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                month TEXT NOT NULL,
                region TEXT NOT NULL CHECK (region IN ('amer', 'apac', 'emea')),
                status TEXT NOT NULL,
                amount_cents INTEGER NOT NULL
            );
            CREATE INDEX paid_by_region ON orders(month, region, id) WHERE status = 'paid';
            CREATE VIEW monthly_revenue AS
            SELECT month, region, count(*) AS orders, sum(amount_cents) AS revenue_cents
            FROM orders WHERE status = 'paid'
            GROUP BY month, region;
        """)
        db.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?)",
            (
                (
                    i,
                    f"2026-{rng.randint(1, 12):02}",
                    rng.choice(["amer", "apac", "emea"]),
                    rng.choice(["paid", "paid", "pending", "refunded"]),
                    rng.randint(100, 50000),
                )
                for i in range(1, 50001)
            ),
        )
        db.commit()


async def demo(path: Path) -> None:
    print(
        f"Python {platform.python_version()}, FastMCP {version('fastmcp')}, SQLite {sqlite3.sqlite_version}"
    )
    with closing(connect(path)) as db:
        for table in ("orders", "monthly_revenue"):
            rows = [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
            payload = json.dumps(rows, separators=(",", ":")).encode()
            print(f"{table}: {len(rows):,} rows, {len(payload):,} bytes")

    async with Client(build_server(path)) as client:
        result = await client.read_resource("db://revenue/2026-03")
        print(result[0].text)
        print(f"Resource body: {len(result[0].text.encode()):,} bytes")
        summary = json.loads(result[0].text)["regions"][0]
        args = {"month": "2026-03", "region": summary["region"]}
        count = total = pages = 0
        while True:
            page = (await client.call_tool("paid_orders", args)).data
            pages += 1
            count += len(page["orders"])
            total += sum(row["amount_cents"] for row in page["orders"])
            if page["next_after_id"] is None:
                break
            args["after_id"] = page["next_after_id"]
        if (count, total) != (summary["orders"], summary["revenue_cents"]):
            raise RuntimeError("paged orders do not match the revenue summary")
        print(f"{args['region']}: {pages} pages, {count} orders, {total} cents")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        path = Path(directory) / "shop.db"
        seed(path)
        asyncio.run(demo(path))
