from datetime import date

import dagster as dg

from scheduled_workflows.orders import START, count_orders

days = dg.DailyPartitionsDefinition(start_date=START.isoformat(), timezone="UTC")


@dg.asset(partitions_def=days)
def daily_orders(context: dg.AssetExecutionContext) -> int:
    count = count_orders(date.fromisoformat(context.partition_key))
    context.add_output_metadata({"orders": count})
    return count
