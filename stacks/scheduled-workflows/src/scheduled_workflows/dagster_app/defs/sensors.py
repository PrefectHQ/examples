import dagster as dg

from scheduled_workflows.orders import delivered_days

from .jobs import report


@dg.sensor(job=report)
def on_delivery():
    for day in delivered_days():
        yield dg.RunRequest(run_key=day.isoformat(), partition_key=day.isoformat())
