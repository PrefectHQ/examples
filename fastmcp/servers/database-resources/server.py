import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Literal

from fastmcp import FastMCP

PAGE_SIZE = 20


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def check_month(month: str) -> None:
    if len(month) != 7 or date.fromisoformat(f"{month}-01").isoformat()[:7] != month:
        raise ValueError("Expected YYYY-MM")


def build_server(path: Path) -> FastMCP:
    mcp = FastMCP("Shop")

    @mcp.resource("db://revenue/{month}", mime_type="application/json")
    def revenue(month: str) -> dict:
        """Paid orders and revenue in cents by region for YYYY-MM."""
        check_month(month)
        with closing(connect(path)) as db:
            rows = db.execute(
                "SELECT region, orders, revenue_cents FROM monthly_revenue "
                "WHERE month = ? ORDER BY region",
                (month,),
            )
            return {"month": month, "regions": [dict(row) for row in rows]}

    @mcp.tool
    def paid_orders(
        month: str, region: Literal["amer", "apac", "emea"], after_id: int = 0
    ) -> dict:
        """Read paid orders for YYYY-MM. Pass next_after_id as after_id until null."""
        check_month(month)
        with closing(connect(path)) as db:
            rows = db.execute(
                "SELECT id, amount_cents FROM orders "
                "WHERE month = ? AND region = ? AND status = 'paid' AND id > ? "
                "ORDER BY id LIMIT ?",
                (month, region, after_id, PAGE_SIZE + 1),
            ).fetchall()
        page = [dict(row) for row in rows[:PAGE_SIZE]]
        return {
            "orders": page,
            "next_after_id": page[-1]["id"] if len(rows) > PAGE_SIZE else None,
        }

    return mcp
