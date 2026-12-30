"""Converted from Airflow DAG `ingest_orders` (ingest_orders.py) by convert_ir.py.

NOTE: callables use Connection / BaseHook.get_connection through an environment shim: it reads AIRFLOW_CONN_<CONN_ID> (a URI or JSON, as Airflow's environment backend does) and raises AirflowNotFoundException naming the variable when it is not set; the Dagster-native form is a ConfigurableResource fed from EnvVar

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import duckdb
import pandas as pd


@dg.asset(
    key=['ingest_orders', 'wait_for_landing_file'],
    group_name='ingest_orders',
    owners=['team:data-eng'],
    tags={'ecommerce': '', 'load': ''},
    retry_policy=dg.RetryPolicy(max_retries=3, delay=15),
    metadata={'airflow_dag': 'ingest_orders', 'airflow_task': 'wait_for_landing_file', 'airflow_operator': 'FileSensor'},
    kinds={'sensor'},
)
def t_wait_for_landing_file(
    context: dg.AssetExecutionContext,
):
    ctx = af_context(context, 'ingest_orders', 'wait_for_landing_file', {}, {})
    return af_poke(context, lambda: file_sensor(render(ctx, 'orders_{{ ds }}.csv'), False, 'landing_fs'), 10.0, 1800.0, False)


def _af_load_to_duckdb(ds: str, ti, **_):
    landing = BaseHook.get_connection("landing_fs").extra_dejson["path"]
    warehouse = BaseHook.get_connection("warehouse_duckdb").host
    df = pd.read_csv(f"{landing}/orders_{ds}.csv")
    df["order_date"] = ds
    with duckdb.connect(warehouse) as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS raw")
        con.execute("CREATE TABLE IF NOT EXISTS raw.orders AS SELECT * FROM df LIMIT 0")
        con.execute("DELETE FROM raw.orders WHERE order_date = ?", [ds])  # idempotent re-runs
        con.execute("INSERT INTO raw.orders SELECT * FROM df")
    ti.xcom_push(key="rows_loaded", value=len(df))


@dg.asset(
    key=['duckdb', 'warehouse', 'raw_orders'],
    group_name='ingest_orders',
    owners=['team:data-eng'],
    tags={'ecommerce': '', 'load': ''},
    deps=[dg.AssetKey(['ingest_orders', 'wait_for_landing_file'])],
    retry_policy=dg.RetryPolicy(max_retries=3, delay=15),
    metadata={'airflow_dag': 'ingest_orders', 'airflow_task': 'load_to_duckdb', 'airflow_operator': 'PythonOperator'},
    kinds={'python'},
)
def t_load_to_duckdb(
    context: dg.AssetExecutionContext,
):
    ctx = af_context(context, 'ingest_orders', 'load_to_duckdb', {}, {})
    return call_with_context(_af_load_to_duckdb, [], {}, ctx)


@dg.asset(
    key=['ingest_orders', 'announce_load'],
    group_name='ingest_orders',
    owners=['team:data-eng'],
    tags={'ecommerce': '', 'load': ''},
    ins={'in_0': dg.AssetIn(key=['duckdb', 'warehouse', 'raw_orders']), 'in_1': dg.AssetIn(key=['ingest_orders', 'wait_for_landing_file'])},
    retry_policy=dg.RetryPolicy(max_retries=3, delay=15),
    metadata={'airflow_dag': 'ingest_orders', 'airflow_task': 'announce_load', 'airflow_operator': 'BashOperator'},
    kinds={'shell'},
)
def t_announce_load(
    context: dg.AssetExecutionContext,
    in_0,
    in_1,
) -> None:
    ctx = af_context(context, 'ingest_orders', 'announce_load', {}, {'load_to_duckdb': in_0, 'wait_for_landing_file': in_1}, keys={'wait_for_landing_file': ['ingest_orders', 'wait_for_landing_file'], 'load_to_duckdb': ['duckdb', 'warehouse', 'raw_orders']})
    run_shell(context, render(ctx, 'echo \'Loaded {{ ti.xcom_pull(task_ids="load_to_duckdb", key="rows_loaded") }} rows for {{ ds }}\''), env=None, cwd=None, timeout=None)


chk_wait_for_landing_file_value = returned_value_check(['ingest_orders', 'wait_for_landing_file'])


chk_load_to_duckdb_value = returned_value_check(['duckdb', 'warehouse', 'raw_orders'])


ingest_orders_job = dg.define_asset_job('ingest_orders', selection=[dg.AssetKey(k) for k in [['ingest_orders', 'wait_for_landing_file'], ['duckdb', 'warehouse', 'raw_orders'], ['ingest_orders', 'announce_load']]])

ingest_orders_schedule = airflow_schedule('ingest_orders_schedule', ingest_orders_job, '0 0 * * *', 'UTC', 'data_interval')
