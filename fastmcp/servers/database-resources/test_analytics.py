import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

import duckdb
from analytics_demo import SEED, build_analytics, investigate

from fastmcp import Client
from fastmcp.exceptions import ToolError


class AnalyticsTest(IsolatedAsyncioTestCase):
    async def test_checkout_counts(self):
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / "events.duckdb")
            with duckdb.connect(path) as db:
                db.execute(SEED.read_text())
            with duckdb.connect(path, read_only=True) as db:
                with self.assertRaises(duckdb.InvalidInputException):
                    db.execute("DELETE FROM checkout_events")
                async with Client(build_analytics(db)) as client:
                    total = 0
                    for outcome in ("paid", "failed"):
                        result = await client.read_resource(
                            f"analytics://daily/{outcome}"
                        )
                        daily = json.loads(result[0].text)
                        self.assertEqual(len(daily), 25)
                        total += sum(daily.values())
                    self.assertEqual(total, 1_000_000)
                    for day, mobile in (("2026-03-13", 400), ("2026-03-14", 2000)):
                        args = {"day": day, "outcome": "failed"}
                        result = await client.call_tool("by_device", args)
                        self.assertEqual(
                            result.data, {"desktop": 400, "mobile": mobile}
                        )
                    with self.assertRaises(ToolError):
                        await client.call_tool(
                            "by_device", {"day": "2026-03-14", "outcome": "other"}
                        )

    async def test_selected_database(self):
        with duckdb.connect() as db:
            db.execute("ATTACH ':memory:' AS fastmcp_checkout")
            db.execute("USE fastmcp_checkout")
            db.execute(SEED.read_text())
            await investigate(db)
