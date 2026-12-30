"""Converted from Airflow DAG `extract_orders` (extract_orders.py) by convert_ir.py.

NOTE: the copied code imports the project's own module(s) ['include']: copy them into the Dagster project (they are not pip packages); ['include'] import Airflow, so they were not copied

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import pendulum
from include.fake_shop_api import fetch_orders
import os
import pandas as pd


def _af_fetch(ds=None) -> list[dict]:
    return fetch_orders(pendulum.parse(ds).date())


@dg.asset(
    key=['extract_orders', 'fetch'],
    group_name='extract_orders',
    owners=['team:data-eng'],
    tags={'ecommerce': '', 'extract': ''},
    retry_policy=dg.RetryPolicy(max_retries=2, delay=10),
    metadata={'airflow_dag': 'extract_orders', 'airflow_task': 'fetch', 'airflow_operator': '_PythonDecoratedOperator'},
    kinds={'python'},
)
def t_fetch(
    context: dg.AssetExecutionContext,
):
    ctx = af_context(context, 'extract_orders', 'fetch', {}, {})
    return call_with_context(_af_fetch, [], {}, ctx)


def _af_write_landing_file(rows: list[dict], ds=None) -> str:
    landing_dir = Variable.get("landing_dir")
    os.makedirs(landing_dir, exist_ok=True)
    path = os.path.join(landing_dir, f"orders_{ds}.csv")
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


@dg.asset(
    key=['extract_orders', 'write_landing_file'],
    group_name='extract_orders',
    owners=['team:data-eng'],
    tags={'ecommerce': '', 'extract': ''},
    ins={'in_0': dg.AssetIn(key=['extract_orders', 'fetch'])},
    retry_policy=dg.RetryPolicy(max_retries=2, delay=10),
    metadata={'airflow_dag': 'extract_orders', 'airflow_task': 'write_landing_file', 'airflow_operator': '_PythonDecoratedOperator'},
    kinds={'python'},
)
def t_write_landing_file(
    context: dg.AssetExecutionContext,
    in_0,
):
    ctx = af_context(context, 'extract_orders', 'write_landing_file', {}, {'fetch': in_0})
    return call_with_context(_af_write_landing_file, [in_0], {}, ctx)


def _af_log_summary(path: str) -> None:
    print(f"Landed {len(pd.read_csv(path))} orders at {path}")


@dg.asset(
    key=['extract_orders', 'log_summary'],
    group_name='extract_orders',
    owners=['team:data-eng'],
    tags={'ecommerce': '', 'extract': ''},
    ins={'in_0': dg.AssetIn(key=['extract_orders', 'write_landing_file'])},
    retry_policy=dg.RetryPolicy(max_retries=2, delay=10),
    metadata={'airflow_dag': 'extract_orders', 'airflow_task': 'log_summary', 'airflow_operator': '_PythonDecoratedOperator'},
    kinds={'python'},
)
def t_log_summary(
    context: dg.AssetExecutionContext,
    in_0,
) -> None:
    _af_log_summary(in_0)


chk_fetch_value = returned_value_check(['extract_orders', 'fetch'])


chk_write_landing_file_value = returned_value_check(['extract_orders', 'write_landing_file'])


extract_orders_job = dg.define_asset_job('extract_orders', selection=[dg.AssetKey(k) for k in [['extract_orders', 'fetch'], ['extract_orders', 'write_landing_file'], ['extract_orders', 'log_summary']]])

extract_orders_schedule = airflow_schedule('extract_orders_schedule', extract_orders_job, '0 0 * * *', 'UTC', 'data_interval')
