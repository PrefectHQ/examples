"""DAG 2 (classic operators): wait for the landing file, load it into DuckDB.

Patterns: FileSensor + fs Connection, PythonOperator, BashOperator with Jinja XCom pull,
retries, Connection lookup via BaseHook, Dataset outlet that triggers DAG 3.
"""

from __future__ import annotations

from datetime import timedelta

import duckdb
import pandas as pd
import pendulum
from airflow import DAG
from airflow.datasets import Dataset
from airflow.hooks.base import BaseHook
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator
from airflow.sensors.filesystem import FileSensor

RAW_ORDERS = Dataset("duckdb://warehouse/raw.orders")


def _load_to_duckdb(ds: str, ti, **_):
    landing = BaseHook.get_connection("landing_fs").extra_dejson["path"]
    warehouse = BaseHook.get_connection("warehouse_duckdb").host
    df = pd.read_csv(f"{landing}/orders_{ds}.csv")
    df["order_date"] = ds
    with duckdb.connect(warehouse) as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS raw")
        con.execute("CREATE TABLE IF NOT EXISTS raw.orders AS SELECT * FROM df LIMIT 0")
        con.execute(
            "DELETE FROM raw.orders WHERE order_date = ?", [ds]
        )  # idempotent re-runs
        con.execute("INSERT INTO raw.orders SELECT * FROM df")
    ti.xcom_push(key="rows_loaded", value=len(df))


with DAG(
    dag_id="ingest_orders",
    schedule="@daily",
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    default_args={
        "retries": 3,
        "retry_delay": timedelta(seconds=15),
        "owner": "data-eng",
    },
    tags=["ecommerce", "load"],
) as dag:
    wait_for_file = FileSensor(
        task_id="wait_for_landing_file",
        fs_conn_id="landing_fs",
        filepath="orders_{{ ds }}.csv",
        poke_interval=10,
        timeout=60 * 30,
        mode="reschedule",
    )

    load = PythonOperator(
        task_id="load_to_duckdb",
        python_callable=_load_to_duckdb,
        outlets=[RAW_ORDERS],
    )

    announce = BashOperator(
        task_id="announce_load",
        bash_command='echo \'Loaded {{ ti.xcom_pull(task_ids="load_to_duckdb", key="rows_loaded") }} rows for {{ ds }}\'',
    )

    wait_for_file >> load >> announce
