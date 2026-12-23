"""DAG 1 (TaskFlow): pull yesterday's orders from the shop API and drop a CSV in the landing zone.

Patterns: TaskFlow API, Variables, retries, XCom (implicit via return values).
"""

from __future__ import annotations

import os
from datetime import timedelta

import pandas as pd
import pendulum
from airflow.decorators import dag, task
from airflow.models import Variable
from include.fake_shop_api import fetch_orders


@dag(
    dag_id="extract_orders",
    schedule="@daily",
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    default_args={
        "retries": 2,
        "retry_delay": timedelta(seconds=10),
        "owner": "data-eng",
    },
    tags=["ecommerce", "extract"],
)
def extract_orders():
    @task
    def fetch(ds=None) -> list[dict]:
        return fetch_orders(pendulum.parse(ds).date())

    @task
    def write_landing_file(rows: list[dict], ds=None) -> str:
        landing_dir = Variable.get("landing_dir")
        os.makedirs(landing_dir, exist_ok=True)
        path = os.path.join(landing_dir, f"orders_{ds}.csv")
        pd.DataFrame(rows).to_csv(path, index=False)
        return path

    @task
    def log_summary(path: str) -> None:
        print(f"Landed {len(pd.read_csv(path))} orders at {path}")

    log_summary(write_landing_file(fetch()))


extract_orders()
