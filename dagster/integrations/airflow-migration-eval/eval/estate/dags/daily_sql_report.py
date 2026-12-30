"""Daily SQL report in SQLite.

Patterns: TaskGroup, SQLExecuteQueryOperator with .sql files from template_searchpath,
Jinja macros (ds, prev_ds, next_ds, execution_date, ds_nodash, macros.ds_add),
trigger_rule="none_failed", DAG-level on_failure_callback.
"""
from __future__ import annotations

import os
import sqlite3

import pendulum
from airflow import DAG
from airflow.hooks.base import BaseHook
from airflow.operators.python import PythonOperator
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
from airflow.utils.task_group import TaskGroup

from include.fake_shop_api import fetch_orders


def _alert(context):
    print(f"ALERT daily_sql_report failed: {context['task_instance'].task_id} {context.get('exception')}")


def _load_orders(ds: str, **_):
    rows = fetch_orders(pendulum.parse(ds).date())
    with sqlite3.connect(BaseHook.get_connection("reporting_sqlite").host) as con:
        con.execute("DELETE FROM orders WHERE ds = ?", (ds,))
        con.executemany(
            "INSERT INTO orders (ds, order_id, sku, quantity, unit_price, status) VALUES (?, ?, ?, ?, ?, ?)",
            [(ds, r["order_id"], r["sku"], r["quantity"], r["unit_price"], r["status"]) for r in rows],
        )
    return len(rows)


with DAG(
    dag_id="daily_sql_report",
    schedule="@daily",
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    template_searchpath=os.path.join(os.path.dirname(__file__), "sql"),
    default_args={"owner": "analytics", "retries": 1, "retry_delay": pendulum.duration(seconds=10)},
    on_failure_callback=_alert,
    tags=["ecommerce", "sql"],
) as dag:
    with TaskGroup("stage") as stage:
        create_tables = SQLExecuteQueryOperator(task_id="create_tables", conn_id="reporting_sqlite", sql="create_tables.sql", split_statements=True)
        record_window = SQLExecuteQueryOperator(task_id="record_window", conn_id="reporting_sqlite", sql="record_window.sql")
        load_orders = PythonOperator(task_id="load_orders", python_callable=_load_orders)
        create_tables >> [record_window, load_orders]

    summarize = SQLExecuteQueryOperator(
        task_id="summarize_day",
        conn_id="reporting_sqlite",
        sql="summarize_day.sql",
        trigger_rule="none_failed",
    )

    stage >> summarize
