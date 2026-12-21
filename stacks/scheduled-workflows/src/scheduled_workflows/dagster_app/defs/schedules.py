import dagster as dg

from scheduled_workflows.orders import delivery, previous_day

from .jobs import report

daily = dg.build_schedule_from_partitioned_job(report, hour_of_day=6)


@dg.schedule(job=report, cron_schedule="0 6 * * *", execution_timezone="UTC")
def if_ready(context: dg.ScheduleEvaluationContext):
    day = previous_day(context.scheduled_execution_time)
    if not delivery(day).is_file():
        return dg.SkipReason(f"Waiting for orders for {day}")
    return dg.RunRequest(partition_key=day.isoformat())
