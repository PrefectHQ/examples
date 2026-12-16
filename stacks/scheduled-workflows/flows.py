"""Serve one trigger policy at a time against a local Prefect server."""

import argparse
from datetime import date, timedelta

from orders import count_orders, delivered_days, delivery, previous_day
from prefect.deployments import run_deployment
from prefect.runtime import flow_run
from prefect.schedules import Cron

from prefect import flow, get_run_logger, serve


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


@flow(name="backfill-orders")
def backfill(start: date, end: date) -> dict[str, int]:
    if end < start:
        raise ValueError("End date must be on or after start date")
    counts = {}
    day = start
    while day <= end:
        counts[day.isoformat()] = daily_orders(report_date=day)
        day += timedelta(days=1)
    return counts


def deployments(mode: str):
    if mode == "delivery":
        return [
            daily_orders.to_deployment(name="report"),
            on_delivery.to_deployment(name="poll", interval=30),
        ]
    return [
        daily_orders.to_deployment(
            name=mode,
            schedule=Cron("0 6 * * *", timezone="UTC"),
            parameters={"if_ready": mode == "if-ready"},
        )
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["daily", "if-ready", "delivery"])
    serve(*deployments(parser.parse_args().mode))
