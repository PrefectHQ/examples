"""DAG 4 (classic, Dataset-triggered on two datasets): quality gate + report.

Patterns: multi-Dataset trigger, BranchPythonOperator, Variable threshold, EmptyOperator.
"""

from __future__ import annotations

import json
import os

import duckdb
import pendulum
from airflow import DAG
from airflow.datasets import Dataset
from airflow.hooks.base import BaseHook
from airflow.models import Variable
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator, PythonOperator

DAILY_REVENUE = Dataset("duckdb://warehouse/marts.daily_revenue")
CUSTOMER_LTV = Dataset("duckdb://warehouse/marts.customer_ltv")


def _check(**_):
    threshold = float(Variable.get("revenue_alert_threshold", default_var=10000))
    with duckdb.connect(
        BaseHook.get_connection("warehouse_duckdb").host, read_only=True
    ) as con:
        latest = con.execute(
            "SELECT revenue FROM marts.daily_revenue ORDER BY order_date DESC LIMIT 1"
        ).fetchone()[0]
    print(f"latest revenue={latest} threshold={threshold}")
    return "write_report" if latest >= threshold else "alert_low_revenue"


def _write_report(**_):
    with duckdb.connect(
        BaseHook.get_connection("warehouse_duckdb").host, read_only=True
    ) as con:
        top = con.execute(
            "SELECT customer_id, lifetime_revenue FROM marts.customer_ltv ORDER BY 2 DESC LIMIT 5"
        ).fetchall()
        rev = con.execute("SELECT * FROM marts.daily_revenue").fetchall()
    out_dir = Variable.get("report_dir")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "revenue_report.json"), "w") as f:
        json.dump(
            {
                "daily_revenue": [[str(d), r, n] for d, r, n in rev],
                "top_customers": top,
            },
            f,
            indent=2,
        )


with DAG(
    dag_id="revenue_report",
    schedule=[DAILY_REVENUE, CUSTOMER_LTV],
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    tags=["ecommerce", "report"],
) as dag:
    check = BranchPythonOperator(
        task_id="check_revenue_threshold", python_callable=_check
    )
    report = PythonOperator(task_id="write_report", python_callable=_write_report)
    alert = EmptyOperator(
        task_id="alert_low_revenue"
    )  # would be a SlackWebhookOperator in prod
    check >> [report, alert]
