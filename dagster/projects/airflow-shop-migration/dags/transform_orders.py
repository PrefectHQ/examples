"""DAG 3 (TaskFlow, Dataset-triggered): build marts with pandas.

Patterns: data-aware scheduling (Dataset), multiple_outputs XCom, pandas transforms.
"""

from __future__ import annotations

import duckdb
import pendulum
from airflow.datasets import Dataset
from airflow.decorators import dag, task
from airflow.hooks.base import BaseHook

RAW_ORDERS = Dataset("duckdb://warehouse/raw.orders")
DAILY_REVENUE = Dataset("duckdb://warehouse/marts.daily_revenue")
CUSTOMER_LTV = Dataset("duckdb://warehouse/marts.customer_ltv")


def _warehouse() -> str:
    return BaseHook.get_connection("warehouse_duckdb").host


@dag(
    dag_id="transform_orders",
    schedule=[RAW_ORDERS],
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    max_active_tasks=1,  # Both mart tasks write to the same DuckDB file.
    default_args={"retries": 1, "owner": "analytics"},
    tags=["ecommerce", "transform"],
)
def transform_orders():
    @task(multiple_outputs=True)
    def clean_orders() -> dict:
        with duckdb.connect(_warehouse()) as con:
            df = con.execute("SELECT * FROM raw.orders").df()
            before = len(df)
            df = df[df["status"] == "paid"].drop_duplicates("order_id")
            df["revenue"] = df["quantity"] * df["unit_price"]
            con.execute("CREATE SCHEMA IF NOT EXISTS staging")
            con.execute(
                "CREATE OR REPLACE TABLE staging.orders_clean AS SELECT * FROM df"
            )
        return {"rows_in": before, "rows_out": len(df)}

    @task(outlets=[DAILY_REVENUE])
    def build_daily_revenue(stats: dict) -> int:
        print(f"cleaning kept {stats['rows_out']}/{stats['rows_in']} rows")
        with duckdb.connect(_warehouse()) as con:
            con.execute("CREATE SCHEMA IF NOT EXISTS marts")
            con.execute(
                """CREATE OR REPLACE TABLE marts.daily_revenue AS
                   SELECT order_date, sum(revenue) AS revenue, count(*) AS orders
                   FROM staging.orders_clean GROUP BY 1 ORDER BY 1"""
            )
            return con.execute("SELECT count(*) FROM marts.daily_revenue").fetchone()[0]

    @task(outlets=[CUSTOMER_LTV])
    def build_customer_ltv(stats: dict) -> int:
        with duckdb.connect(_warehouse()) as con:
            df = con.execute("SELECT * FROM staging.orders_clean").df()
            ltv = df.groupby("customer_id", as_index=False).agg(
                lifetime_revenue=("revenue", "sum"), orders=("order_id", "nunique")
            )
            con.execute("CREATE SCHEMA IF NOT EXISTS marts")
            con.execute(
                "CREATE OR REPLACE TABLE marts.customer_ltv AS SELECT * FROM ltv"
            )
            return len(ltv)

    stats = clean_orders()
    build_daily_revenue(stats)
    build_customer_ltv(stats)


transform_orders()
