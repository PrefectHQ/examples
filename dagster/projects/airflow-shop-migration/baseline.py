"""Run the four Airflow DAGs once in Compose, then export them for conversion."""

import subprocess
import sys

import pendulum
from airflow.models import DagBag
from airflow.utils.db import initdb

DAGS = "/opt/airflow/dags"
DAY = pendulum.datetime(2026, 11, 24, tz="UTC")

if __name__ == "__main__":
    initdb()
    bag = DagBag(dag_folder=DAGS, include_examples=False)
    if bag.import_errors:
        raise RuntimeError(bag.import_errors)
    for name in (
        "extract_orders",
        "ingest_orders",
        "transform_orders",
        "revenue_report",
    ):
        run = bag.dags[name].test(execution_date=DAY)
        if run.state != "success":
            raise RuntimeError(f"{name} finished in state {run.state}")
        print(f"Airflow: {name} succeeded", flush=True)

    subprocess.run(
        [sys.executable, "/scripts/airflow_ir.py", DAGS, "--out", "/output/ir.json"],
        check=True,
    )
