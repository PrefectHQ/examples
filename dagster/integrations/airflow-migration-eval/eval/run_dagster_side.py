"""Dagster side: run each converted job the way its schedule would on the 2026-12-02 00:00 UTC tick.

The run request comes from the generated schedule itself. Asset-triggered jobs run after their
producers. Run it with the Dagster project's interpreter: python run_dagster_side.py OUT_DIR
"""

import datetime as dt
import os
import shutil
import sys
from pathlib import Path

OUT = Path(sys.argv[1]).resolve()
shutil.rmtree(OUT, ignore_errors=True)
for p in ("landing", "reports", "exports"):
    (OUT / p).mkdir(parents=True)
os.environ.update(
    {
        "AIRFLOW_VAR_LANDING_DIR": str(OUT / "landing"),
        "AIRFLOW_VAR_REPORT_DIR": str(OUT / "reports"),
        "AIRFLOW_VAR_EXPORT_DIR": str(OUT / "exports"),
        "AIRFLOW_VAR_REVENUE_ALERT_THRESHOLD": "20000",
        "AIRFLOW_VAR_EXPORT_REGIONS": '["eu", "us", "apac"]',
        "AIRFLOW_CONN_LANDING_FS": '{"conn_type": "fs", "extra": {"path": "%s"}}'
        % (OUT / "landing"),
        "AIRFLOW_CONN_WAREHOUSE_DUCKDB": '{"conn_type": "generic", "host": "%s"}'
        % (OUT / "warehouse.duckdb"),
        "AIRFLOW_CONN_REPORTING_SQLITE": '{"conn_type": "sqlite", "host": "%s"}'
        % (OUT / "reporting.db"),
        "REPORTING_SQLITE_URL": "sqlite:///%s" % (OUT / "reporting.db"),
    }
)

import dagster as dg  # noqa: E402

from shop_dagster.definitions import defs  # noqa: E402

D = defs()
instance = dg.DagsterInstance.ephemeral()
tick = dt.datetime(2026, 12, 2, tzinfo=dt.UTC)
failed = []


def run(job_name: str, tags: dict) -> None:
    result = D.resolve_job_def(job_name).execute_in_process(
        instance=instance, raise_on_error=False, tags=tags
    )
    if not result.success:
        failed.append(job_name)
    print(f"== {job_name} success={result.success}")


for name in [
    "extract_orders",
    "ingest_orders",
    "daily_sql_report",
    "region_fanout",
    "export_orders_eu",
    "export_orders_us",
]:
    schedule = D.resolve_schedule_def(f"{name}_schedule")
    context = dg.build_schedule_context(
        instance=instance, scheduled_execution_time=tick
    )
    run(name, dict(schedule.evaluate_tick(context).run_requests[0].tags))
for name in ["transform_orders", "revenue_report", "warehouse_audit"]:
    run(name, {})

if failed:
    sys.exit(f"Failed jobs: {', '.join(failed)}")
