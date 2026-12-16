from datetime import date

from prefect import flow, get_run_logger
from prefect.deployments import run_deployment
from prefect.runtime import flow_run

from scheduled_workflows.orders import (
    count_orders,
    delivered_days,
    delivery,
    previous_day,
)


@flow(name="daily-orders")
def daily_orders(report_date: date | None = None, if_ready: bool = False) -> int | None:
    day = report_date or previous_day(flow_run.scheduled_start_time)
    if if_ready and not delivery(day).is_file():
        get_run_logger().info("No delivery for %s, skipping the report", day)
        return None
    count = count_orders(day)
    get_run_logger().info("%s order count = %d", day, count)
    return count


@flow(name="watch-orders")
def on_delivery() -> list[str]:
    runs = []
    for day in delivered_days():
        run = run_deployment(
            name="daily-orders/report",
            parameters={"report_date": day.isoformat()},
            idempotency_key=f"orders-delivery-{day}",
            timeout=0,
            as_subflow=False,
        )
        runs.append(str(run.id))
    return runs
