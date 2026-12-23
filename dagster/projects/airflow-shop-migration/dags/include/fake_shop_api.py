"""Stand-in for a vendor's e-commerce API.

Real teams would call Shopify / Stripe here. We generate deterministic orders per
day so the demo runs offline and every run is reproducible.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

PRODUCTS = [
    ("SKU-100", "Trail running shoes", 129.0),
    ("SKU-200", "Merino base layer", 89.0),
    ("SKU-300", "Insulated bottle", 34.0),
    ("SKU-400", "Headlamp", 49.0),
    ("SKU-500", "Ultralight tent", 399.0),
]


def fetch_orders(for_day: date, n: int = 250) -> list[dict]:
    rng = random.Random(for_day.toordinal())
    rows = []
    for i in range(n):
        sku, name, price = rng.choice(PRODUCTS)
        qty = rng.choice([1, 1, 1, 2, 3])
        ts = datetime.combine(for_day, datetime.min.time()) + timedelta(
            seconds=rng.randint(0, 86399)
        )
        rows.append(
            {
                "order_id": f"{for_day:%Y%m%d}-{i:05d}",
                "customer_id": f"C{rng.randint(1, 120):04d}",
                "sku": sku,
                "product_name": name,
                "quantity": qty,
                "unit_price": price,
                "status": rng.choices(
                    ["paid", "refunded", "pending"], weights=[90, 4, 6]
                )[0],
                "ordered_at": ts.isoformat(),
            }
        )
    return rows
