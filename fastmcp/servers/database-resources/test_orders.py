import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from mcp.shared.exceptions import MCPError
from server import PAGE_SIZE, build_server, connect

from fastmcp import Client
from fastmcp.exceptions import ToolError
from main import seed


class OrdersTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "shop.db"
        seed(self.path)
        self.client = await self.enterAsyncContext(Client(build_server(self.path)))

    def test_read_only(self):
        with (
            closing(connect(self.path)) as db,
            self.assertRaisesRegex(sqlite3.OperationalError, "readonly"),
        ):
            db.execute("DELETE FROM orders")

    async def test_inputs(self):
        with self.assertRaises(MCPError):
            await self.client.read_resource("db://revenue/2026-13")
        with self.assertRaises(ToolError):
            await self.client.call_tool(
                "paid_orders", {"month": "2026-03", "region": "all"}
            )
        result = await self.client.read_resource("db://revenue/2025-03")
        self.assertEqual(json.loads(result[0].text)["regions"], [])

    async def test_cursor(self):
        args = {"month": "2026-03", "region": "amer"}
        with closing(connect(self.path)) as db:
            ids = [
                row["id"]
                for row in db.execute(
                    "SELECT id FROM orders WHERE month = '2026-03' AND region = 'amer' "
                    "AND status = 'paid' ORDER BY id"
                )
            ]
        for remaining in (PAGE_SIZE + 1, PAGE_SIZE, 1, 0):
            args["after_id"] = ids[-remaining - 1]
            page = (await self.client.call_tool("paid_orders", args)).data
            expected = ids[len(ids) - remaining :][:PAGE_SIZE]
            self.assertEqual([row["id"] for row in page["orders"]], expected)
            self.assertEqual(
                page["next_after_id"], expected[-1] if remaining > PAGE_SIZE else None
            )
