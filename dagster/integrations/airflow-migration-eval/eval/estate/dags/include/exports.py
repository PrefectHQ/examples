"""Callables for the dag-factory export DAGs (dags/factory/orders_exports.yml)."""
from __future__ import annotations

import csv
import os

import pendulum
from airflow.models import Variable

from include.regions import orders_for_region


def export_region(region: str, ds: str, **_) -> int:
    rows = orders_for_region(pendulum.parse(ds).date(), region)
    base = os.path.realpath(Variable.get("export_dir"))
    out_dir = os.path.realpath(os.path.join(base, region))
    path = os.path.realpath(os.path.join(out_dir, f"orders_{ds}.csv"))
    if os.path.commonpath([base, path]) != base:
        raise ValueError(f"export path {path} is outside export_dir {base}")
    os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"exported {len(rows)} {region} orders to {path}")
    return len(rows)
