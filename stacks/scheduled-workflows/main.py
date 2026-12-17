"""Run both implementations against temporary files and a temporary Prefect API."""

from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import dagster as dg
from prefect.testing.utilities import prefect_test_harness

from scheduled_workflows import orders
from scheduled_workflows.dagster_app.definitions import defs
from scheduled_workflows.prefect_app.backfill import backfill
from scheduled_workflows.prefect_app.deployments import deployments
from scheduled_workflows.prefect_app.flows import daily_orders
from scheduled_workflows.prefect_app.flows import on_delivery as poll


def compare():
    repo = defs().get_repository_def()
    if_ready = repo.get_schedule_def("if_ready")
    on_delivery = repo.get_sensor_def("on_delivery")
    tick = datetime(2026, 2, 4, 6, tzinfo=UTC)
    ctx = dg.build_schedule_context(scheduled_execution_time=tick, repository_def=repo)
    sensor = dg.build_sensor_context(repository_def=repo)
    first, second = date(2026, 2, 2), date(2026, 2, 3)
    daily = repo.get_schedule_def("report_schedule")
    [request] = daily.evaluate_tick(ctx).run_requests
    assert request.partition_key == str(second)
    assert orders.previous_day(tick) == second

    for mode in ("daily", "if-ready"):
        [deployment] = deployments(mode)
        deployment.apply()
    # Only register the report. Call the polling flow ourselves for deterministic ticks.
    report, _ = deployments("delivery")
    report.apply()
    assert if_ready.evaluate_tick(ctx).skip_message
    assert daily_orders(report_date=second, if_ready=True) is None
    assert not on_delivery.evaluate_tick(sensor).run_requests
    assert poll() == []
    print("06:00 UTC | Both conditional checks skipped the missing report.")

    orders.delivery(second).write_text("A101\nA102\n")
    [ready] = if_ready.evaluate_tick(ctx).run_requests
    assert ready.partition_key == str(second)
    [late] = on_delivery.evaluate_tick(sensor).run_requests
    assert late.partition_key == late.run_key == str(second)
    [run_id] = poll()
    assert poll() == [run_id]
    print("Late delivery | Stable Dagster run key and one Prefect run ID across polls.")

    job = repo.get_job("report")

    def materialize(day):
        result = job.execute_in_process(partition_key=str(day))
        return result.output_for_node("daily_orders")

    assert materialize(second) == daily_orders(report_date=second) == 2
    orders.delivery(second).write_text("A101\nA102\nA103\n")
    assert poll() == [run_id]
    assert materialize(second) == daily_orders(report_date=second) == 3
    print("Correction | February 3 changed from 2 orders to 3 in both systems.")

    orders.delivery(first).write_text("A100\n")
    counts = {str(day): materialize(day) for day in (first, second)}
    assert counts == backfill(first, second) == {str(first): 1, str(second): 3}
    print("Backfill | Both reports agree", counts)


if __name__ == "__main__":
    with TemporaryDirectory() as folder, prefect_test_harness():
        orders.INBOX = Path(folder)
        compare()
