"""Converted from Airflow DAG `export_orders_us` (load_factory_dags.py) by convert_ir.py.

NOTE: the copied code imports the project's own module(s) ['include']: copy them into the Dagster project (they are not pip packages); ['include'] import Airflow, so they were not copied

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import csv
import os
import pendulum
from include.regions import orders_for_region


def _af_export_region(region: str, ds: str, **_) -> int:
    rows = orders_for_region(pendulum.parse(ds).date(), region)
    base = os.path.realpath(Variable.get("export_dir"))
    out_dir = os.path.realpath(os.path.join(base, region))
    path = os.path.realpath(os.path.join(out_dir, f"orders_{ds}.csv"))
    if os.path.commonpath([base, path]) != base:
        raise ValueError(f"export path {path} is outside export_dir {base}")
    os.makedirs(out_dir, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"exported {len(rows)} {region} orders to {path}")
    return len(rows)


@dg.asset(
    key=['export_orders_us', 'export_region'],
    group_name='export_orders_us',
    owners=['team:partnerships'],
    tags={'dag-factory': '', 'dagfactory': '', 'ecommerce': '', 'export': ''},
    description='Daily US order export for the US fulfilment partner',
    retry_policy=dg.RetryPolicy(max_retries=1, delay=300),
    metadata={'airflow_dag': 'export_orders_us', 'airflow_task': 'export_region', 'airflow_operator': 'PythonOperator'},
    kinds={'python'},
)
def t_export_region(
    context: dg.AssetExecutionContext,
):
    ctx = af_context(context, 'export_orders_us', 'export_region', {}, {})
    return call_with_context(_af_export_region, [], {'region': 'us'}, ctx)


@dg.asset(
    key=['export_orders_us', 'notify_partner'],
    group_name='export_orders_us',
    owners=['team:partnerships'],
    tags={'dag-factory': '', 'dagfactory': '', 'ecommerce': '', 'export': ''},
    description='Daily US order export for the US fulfilment partner',
    ins={'in_0': dg.AssetIn(key=['export_orders_us', 'export_region'])},
    retry_policy=dg.RetryPolicy(max_retries=1, delay=300),
    metadata={'airflow_dag': 'export_orders_us', 'airflow_task': 'notify_partner', 'airflow_operator': 'BashOperator'},
    kinds={'shell'},
)
def t_notify_partner(
    context: dg.AssetExecutionContext,
    in_0,
) -> None:
    ctx = af_context(context, 'export_orders_us', 'notify_partner', {}, {'export_region': in_0}, keys={'export_region': ['export_orders_us', 'export_region']})
    run_shell(context, render(ctx, 'echo \'US export for {{ ds }}: {{ ti.xcom_pull(task_ids="export_region") }} orders\''), env=None, cwd=None, timeout=None)


chk_export_region_value = returned_value_check(['export_orders_us', 'export_region'])


export_orders_us_job = dg.define_asset_job('export_orders_us', selection=[dg.AssetKey(k) for k in [['export_orders_us', 'export_region'], ['export_orders_us', 'notify_partner']]])

export_orders_us_schedule = airflow_schedule('export_orders_us_schedule', export_orders_us_job, '0 0 * * *', 'UTC', 'data_interval')
