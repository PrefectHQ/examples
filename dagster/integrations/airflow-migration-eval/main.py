"""Fail the partner feed on purpose and list every signal that reports it.

Airflow's warehouse_audit DAG uses trigger_rule="all_done", so the audit publishes even when the
optional partner feed is missing, and an on_failure_callback appends a line to alerts.jsonl. This runs
the converted Dagster version with the feed missing and checks four things: the audit still
published, the converted callback still wrote its alert, what Dagster recorded for the step, and
whether the hand-written asset check in defs/warehouse_audit_checks.py caught it.
"""

import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

OUT = Path(tempfile.mkdtemp(prefix="warehouse-audit-"))
for folder in ("landing", "reports"):
    (OUT / folder).mkdir()
os.environ.update(
    {
        "AIRFLOW_VAR_LANDING_DIR": str(OUT / "landing"),
        "AIRFLOW_VAR_REPORT_DIR": str(OUT / "reports"),
        "AIRFLOW_VAR_REVENUE_ALERT_THRESHOLD": "20000",
        "AIRFLOW_CONN_LANDING_FS": '{"conn_type": "fs", "extra": {"path": "%s"}}'
        % (OUT / "landing"),
        "AIRFLOW_CONN_WAREHOUSE_DUCKDB": '{"conn_type": "generic", "host": "%s"}'
        % (OUT / "warehouse.duckdb"),
    }
)

import dagster as dg  # noqa: E402

from shop_dagster.definitions import defs  # noqa: E402


def run_audit() -> dict:
    """Load a day of orders into DuckDB, then run warehouse_audit with no partner feed."""
    definitions = defs()
    instance = dg.DagsterInstance.ephemeral()
    tick = dt.datetime(2026, 12, 2, tzinfo=dt.UTC)
    for name in ("extract_orders", "ingest_orders"):
        schedule = definitions.resolve_schedule_def(f"{name}_schedule")
        request = schedule.evaluate_tick(
            dg.build_schedule_context(instance=instance, scheduled_execution_time=tick)
        )
        tags = dict(request.run_requests[0].tags)
        definitions.resolve_job_def(name).execute_in_process(
            instance=instance, tags=tags
        )

    result = definitions.resolve_job_def("warehouse_audit").execute_in_process(
        instance=instance, raise_on_error=False
    )
    step = next(
        e.event_type_value
        for e in reversed(result.all_events)
        if e.step_key
        and e.step_key.endswith("probe_partner_feed")
        and e.event_type_value.startswith("STEP_")
    )
    checks = {
        e.event_specific_data.check_name: e.event_specific_data.passed
        for e in result.all_events
        if e.event_type_value == "ASSET_CHECK_EVALUATION"
    }
    alerts = OUT / "reports" / "alerts.jsonl"
    return {
        "run_succeeded": result.success,
        "audit_published": any((OUT / "reports").glob("audit_*.json")),
        "legacy_alert": [
            json.loads(line)["task_id"] for line in alerts.read_text().splitlines()
        ]
        if alerts.exists()
        else [],
        "partner_feed_step": step,
        "partner_feed_check_passed": checks.get("partner_feed_delivered"),
    }


if __name__ == "__main__":
    signals = run_audit()
    print(f"Run succeeded:                {signals['run_succeeded']}")
    print(f"Audit published (all_done):   {signals['audit_published']}")
    print(f"Converted callback alerted:   {', '.join(signals['legacy_alert']) or 'no'}")
    print(f"Dagster step status:          {signals['partner_feed_step']}")
    print(
        f"partner_feed_delivered check: {'passed' if signals['partner_feed_check_passed'] else 'FAILED'}"
    )
    caught = signals["legacy_alert"] and signals["partner_feed_check_passed"] is False
    sys.exit(0 if caught and signals["audit_published"] else 1)
