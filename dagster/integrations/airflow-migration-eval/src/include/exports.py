"""Callables for the dag-factory export DAGs (dags/factory/orders_exports.yml)."""
from __future__ import annotations

import csv
import os

import pendulum
from airflow.models import Variable

from include.regions import orders_for_region


def export_region(region: str, ds: str, **_) -> int:
    rows = orders_for_region(pendulum.parse(ds).date(), region)
    out_dir = os.path.join(Variable.get("export_dir"), region)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"orders_{ds}.csv")
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"exported {len(rows)} {region} orders to {path}")
    return len(rows)
