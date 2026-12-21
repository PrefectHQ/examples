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


def check(ok: object, what: str) -> None:
    """Fail loudly even under `python -O`, where assert statements are skipped."""
    if not ok:
        raise RuntimeError(f"Check failed: {what}")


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
    check(request.partition_key == str(second), "request.partition_key == str(second)")
    check(orders.previous_day(tick) == second, "orders.previous_day(tick) == second")

    for mode in ("daily", "if-ready"):
        [deployment] = deployments(mode)
        deployment.apply()
    # Only register the report. Call the polling flow ourselves for deterministic ticks.
    report, _ = deployments("delivery")
    report.apply()
    check(
        if_ready.evaluate_tick(ctx).skip_message,
        "if_ready.evaluate_tick(ctx).skip_message",
    )
    check(
        daily_orders(report_date=second, if_ready=True) is None,
        "daily_orders(report_date=second, if_ready=True) is None",
    )
    check(
        not on_delivery.evaluate_tick(sensor).run_requests,
        "not on_delivery.evaluate_tick(sensor).run_requests",
    )
    check(poll() == [], "poll() == []")
    print("06:00 UTC | Both conditional checks skipped the missing report.")

    orders.delivery(second).write_text("A101\nA102\n")
    [ready] = if_ready.evaluate_tick(ctx).run_requests
    check(ready.partition_key == str(second), "ready.partition_key == str(second)")
    [late] = on_delivery.evaluate_tick(sensor).run_requests
    check(
        late.partition_key == late.run_key == str(second),
        "late.partition_key == late.run_key == str(second)",
    )
    [run_id] = poll()
    check(poll() == [run_id], "poll() == [run_id]")
    print("Late delivery | Stable Dagster run key and one Prefect run ID across polls.")

    job = repo.get_job("report")

    def materialize(day):
        result = job.execute_in_process(partition_key=str(day))
        return result.output_for_node("daily_orders")

    check(
        materialize(second) == daily_orders(report_date=second) == 2,
        "materialize(second) == daily_orders(report_date=second) == 2",
    )
    orders.delivery(second).write_text("A101\nA102\nA103\n")
    check(poll() == [run_id], "poll() == [run_id]")
    check(
        materialize(second) == daily_orders(report_date=second) == 3,
        "materialize(second) == daily_orders(report_date=second) == 3",
    )
    print("Correction | February 3 changed from 2 orders to 3 in both systems.")

    orders.delivery(first).write_text("A100\n")
    counts = {str(day): materialize(day) for day in (first, second)}
    check(
        counts == backfill(first, second) == {str(first): 1, str(second): 3},
        "counts == backfill(first, second) == {str(first): 1, str(second): 3}",
    )
    print("Backfill | Both reports agree", counts)


if __name__ == "__main__":
    with TemporaryDirectory() as folder, prefect_test_harness():
        orders.INBOX = Path(folder)
        compare()
