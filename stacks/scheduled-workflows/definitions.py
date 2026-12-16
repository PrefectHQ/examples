from datetime import date

from orders import START, count_orders, delivered_days, delivery, previous_day

import dagster as dg

days = dg.DailyPartitionsDefinition(start_date=START.isoformat(), timezone="UTC")


@dg.asset(partitions_def=days)
def daily_orders(context: dg.AssetExecutionContext) -> int:
    count = count_orders(date.fromisoformat(context.partition_key))
    context.add_output_metadata({"orders": count})
    return count


report = dg.define_asset_job("report", selection=[daily_orders])
daily = dg.build_schedule_from_partitioned_job(report, hour_of_day=6)


@dg.schedule(job=report, cron_schedule="0 6 * * *", execution_timezone="UTC")
def if_ready(context: dg.ScheduleEvaluationContext):
    day = previous_day(context.scheduled_execution_time)
    if not delivery(day).is_file():
        return dg.SkipReason(f"Waiting for orders for {day}")
    return dg.RunRequest(partition_key=day.isoformat())


@dg.sensor(job=report)
def on_delivery():
    for day in delivered_days():
        yield dg.RunRequest(run_key=day.isoformat(), partition_key=day.isoformat())


defs = dg.Definitions(
    assets=[daily_orders],
    jobs=[report],
    schedules=[daily, if_ready],
    sensors=[on_delivery],
)
