"""Audit the warehouse after each load.

Patterns: custom operators from plugins/ (one reads the metadata DB through a
SQLAlchemy session), BaseHook.get_connection in a callable, an optional check whose
failure fires on_failure_callback, and a trigger_rule="all_done" publish step.
"""
from __future__ import annotations

import json
import os

import pendulum
from airflow import DAG
from airflow.datasets import Dataset
from airflow.exceptions import AirflowException
from airflow.hooks.base import BaseHook
from airflow.models import Variable
from airflow.operators.python import PythonOperator
from shop_operators import MetadataConfigOperator, OrderCountOperator

RAW_ORDERS = Dataset("duckdb://warehouse/raw.orders")


def _record_failure(context):
    """on_failure_callback: append an alert line (stand-in for a Slack/PagerDuty call)."""
    ti = context["task_instance"]
    alerts = os.path.join(Variable.get("report_dir"), "alerts.jsonl")
    os.makedirs(os.path.dirname(alerts), exist_ok=True)
    with open(alerts, "a") as f:
        f.write(json.dumps({"dag_id": ti.dag_id, "task_id": ti.task_id, "run_id": ti.run_id, "error": str(context.get("exception"))}) + "\n")


def _describe_warehouse(**_):
    conn = BaseHook.get_connection("warehouse_duckdb")
    exists = os.path.exists(conn.host)
    print(f"warehouse_duckdb: type={conn.conn_type} host={conn.host} exists={exists}")
    if not exists:
        raise AirflowException(f"warehouse file missing: {conn.host}")
    return conn.host


def _probe_partner_feed(ds: str, **_):
    """Optional partner feed. Missing most days; the audit still publishes."""
    path = f"/opt/airflow/data/partner/feed_{ds}.csv"
    if not os.path.exists(path):
        raise AirflowException(f"partner feed not delivered: {path}")
    return path


def _publish(ds: str, ti, **_):
    report = {
        "ds": ds,
        "config": ti.xcom_pull(task_ids="read_config"),
        "raw_rows": ti.xcom_pull(task_ids="count_raw_orders"),
        "paid_rows": ti.xcom_pull(task_ids="count_paid_orders"),
        "warehouse": ti.xcom_pull(task_ids="describe_warehouse"),
        "partner_feed": ti.xcom_pull(task_ids="probe_partner_feed"),
    }
    out = os.path.join(Variable.get("report_dir"), f"audit_{ds}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump(report, f, indent=2, default=str)
    print(json.dumps(report, default=str))


with DAG(
    dag_id="warehouse_audit",
    schedule=[RAW_ORDERS],
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    default_args={"owner": "data-eng", "retries": 2, "retry_delay": pendulum.duration(seconds=20), "on_failure_callback": _record_failure},
    tags=["ecommerce", "audit"],
) as dag:
    read_config = MetadataConfigOperator(task_id="read_config", variable_key="revenue_alert_threshold", conn_id="warehouse_duckdb")
    count_raw = OrderCountOperator(task_id="count_raw_orders", table="raw.orders")
    count_paid = OrderCountOperator(task_id="count_paid_orders", table="raw.orders", where="status = 'paid'")
    describe = PythonOperator(task_id="describe_warehouse", python_callable=_describe_warehouse)
    probe = PythonOperator(task_id="probe_partner_feed", python_callable=_probe_partner_feed, retries=0)
    publish = PythonOperator(task_id="publish_audit", python_callable=_publish, trigger_rule="all_done")

    describe >> [count_raw, count_paid]
    [read_config, count_raw, count_paid, probe] >> publish
