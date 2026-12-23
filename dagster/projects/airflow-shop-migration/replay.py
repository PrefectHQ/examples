"""Run the generated Dagster jobs against a fresh warehouse for the same day."""

import json
import os
import sys
from pathlib import Path
from threading import Timer
from uuid import uuid4

from compare import DAY, compare

import dagster as dg


def replay(run: Path) -> None:
    sys.path.insert(0, str(run))
    from shop.definitions import defs

    baseline = run / "airflow"
    output = run / "dagster"
    landing = output / "landing"
    warehouse = output / "warehouse.duckdb"
    os.environ.update(
        AIRFLOW_VAR_LANDING_DIR=str(landing),
        AIRFLOW_VAR_REPORT_DIR=str(output / "reports"),
        AIRFLOW_VAR_REVENUE_ALERT_THRESHOLD="10000",
        AIRFLOW_CONN_LANDING_FS=json.dumps(
            {"conn_type": "fs", "extra": {"path": str(landing)}}
        ),
        AIRFLOW_CONN_WAREHOUSE_DUCKDB=json.dumps(
            {"conn_type": "generic", "host": str(warehouse)}
        ),
    )

    def execute(name: str, **options) -> None:
        job = defs.resolve_job_def(name)
        job.execute_in_process(
            tags={"airflow/logical_date": f"{DAY}T00:00:00+00:00"},
            run_config={"loggers": {"console": {"config": {"log_level": "ERROR"}}}},
            **options,
        )
        print(f"Dagster: {name} succeeded", flush=True)

    execute("extract_orders")
    delivery = landing / f"orders_{DAY}.csv"
    if delivery.read_bytes() != (baseline / "landing" / delivery.name).read_bytes():
        raise SystemExit("The generated shop CSV differs from the Airflow input.")

    # Start the clock at the wait step, even on a slow first launch.
    staged = delivery.rename(output / delivery.name)
    timer = Timer(16, staged.rename, args=[delivery])

    def schedule_delivery(entry: dg.EventLogEntry) -> None:
        if (
            entry.dagster_event_type == dg.DagsterEventType.STEP_START
            and entry.step_key == "ingest_orders__wait_for_landing_file"
        ):
            print(
                "Wait step started with an empty folder. Delivering the CSV in 16 seconds...",
                flush=True,
            )
            timer.start()

    with dg.DagsterInstance.ephemeral() as instance:
        run_id = str(uuid4())
        instance.add_event_listener(run_id, schedule_delivery)
        try:
            execute("ingest_orders", instance=instance, run_id=run_id)
        finally:
            timer.cancel()
            if timer.ident is not None:
                timer.join()
    if not compare(baseline / warehouse.name, warehouse):
        raise SystemExit("The first load differs from Airflow.")

    print("Loading the same file again...")
    execute("ingest_orders")
    if not compare(baseline / warehouse.name, warehouse):
        raise SystemExit("The second load differs from Airflow.")

    execute("transform_orders")
    execute("revenue_report")
    report = Path("reports/revenue_report.json")
    if json.loads((baseline / report).read_text()) != json.loads(
        (output / report).read_text()
    ):
        raise SystemExit("The two revenue reports differ.")
    print("The revenue and top customers match.")


if __name__ == "__main__":
    replay(Path(sys.argv[1]).resolve())
