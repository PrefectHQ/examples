"""Region lookup shared by the export and fan-out DAGs.

The fake shop has no region column, so customers are bucketed by id.
"""
from __future__ import annotations

from datetime import date

from include.fake_shop_api import fetch_orders


def region_of(customer_id: str) -> str:
    n = int(customer_id[1:])
    if n <= 50:
        return "eu"
    if n <= 100:
        return "us"
    return "apac"


def orders_for_region(day: date, region: str) -> list[dict]:
    return [o for o in fetch_orders(day) if region_of(o["customer_id"]) == region]
