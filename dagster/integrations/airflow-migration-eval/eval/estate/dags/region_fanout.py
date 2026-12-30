"""Dynamic task mapping: score each region from a Variable list, then summarize.

Patterns: TaskFlow .partial().expand() over a list computed at run time, a classic
PythonOperator mapped with .expand(op_kwargs=...), a reduce step over mapped results.
"""
from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.decorators import dag, task
from airflow.models import Variable
from airflow.operators.python import PythonOperator

from include.regions import orders_for_region


def _top_sku(region: str, ds: str, **_) -> str:
    counts: dict[str, int] = {}
    for o in orders_for_region(pendulum.parse(ds).date(), region):
        counts[o["sku"]] = counts.get(o["sku"], 0) + o["quantity"]
    best = max(counts, key=counts.get)
    print(f"{region}: top sku {best} ({counts[best]} units)")
    return best


@dag(
    dag_id="region_fanout",
    schedule="@daily",
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    default_args={"retries": 1, "retry_delay": timedelta(seconds=10), "owner": "data-eng"},
    tags=["ecommerce", "mapping"],
)
def region_fanout():
    @task
    def list_regions() -> list[str]:
        return Variable.get("export_regions", deserialize_json=True)

    @task
    def score_region(region: str, min_orders: int, ds=None) -> dict:
        rows = orders_for_region(pendulum.parse(ds).date(), region)
        revenue = round(sum(r["quantity"] * r["unit_price"] for r in rows if r["status"] == "paid"), 2)
        return {"region": region, "orders": len(rows), "revenue": revenue, "ok": len(rows) >= min_orders}

    @task
    def summarize(results: list[dict]) -> float:
        for r in results:
            print(r)
        failing = [r["region"] for r in results if not r["ok"]]
        if failing:
            print(f"regions under the order floor: {failing}")
        return round(sum(r["revenue"] for r in results), 2)

    regions = list_regions()
    scores = score_region.partial(min_orders=20).expand(region=regions)
    summarize(scores)

    PythonOperator.partial(task_id="top_sku", python_callable=_top_sku).expand(
        op_kwargs=[{"region": "eu"}, {"region": "us"}, {"region": "apac"}]
    )


region_fanout()
