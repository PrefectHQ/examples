"""Converted from Airflow DAG `daily_sql_report` (daily_sql_report.py) by convert_ir.py.

NOTE: DAG-level callbacks run in run-status sensors on this DAG's job (on_failure_callback): they need the sensor daemon, run after the run ends rather than inside it, and receive a minimal context (dag, dag_run, run_id, logical_date, reason, exception message; no task instance)
NOTE: the copied code imports the project's own module(s) ['include']: copy them into the Dagster project (they are not pip packages); ['include'] import Airflow, so they were not copied
NOTE: callables use Connection / BaseHook.get_connection through an environment shim: it reads AIRFLOW_CONN_<CONN_ID> (a URI or JSON, as Airflow's environment backend does) and raises AirflowNotFoundException naming the variable when it is not set; the Dagster-native form is a ConfigurableResource fed from EnvVar

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import sqlite3
import pendulum
from include.fake_shop_api import fetch_orders

def _af_dagcb_daily_sql_report_failure_0(context):
    print(f"ALERT daily_sql_report failed: {context['task_instance'].task_id} {context.get('exception')}")


@dg.asset(
    key=['daily_sql_report', 'stage', 'create_tables'],
    group_name='daily_sql_report',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'sql': ''},
    retry_policy=dg.RetryPolicy(max_retries=1, delay=10),
    metadata={'airflow_dag': 'daily_sql_report', 'airflow_task': 'stage.create_tables', 'airflow_operator': 'SqlQuery'},
    kinds={'sql'},
)
def t_stage_create_tables(
    context: dg.AssetExecutionContext,
) -> None:
    sql_run(context, 'reporting_sqlite', ['CREATE TABLE IF NOT EXISTS orders (ds TEXT, order_id TEXT, sku TEXT, quantity INTEGER, unit_price REAL, status TEXT);\nCREATE TABLE IF NOT EXISTS run_windows (ds TEXT PRIMARY KEY, prev_ds TEXT, next_ds TEXT, execution_date TEXT, ds_nodash TEXT, week_ago TEXT);\nCREATE TABLE IF NOT EXISTS daily_summary (ds TEXT PRIMARY KEY, orders INTEGER, units INTEGER, paid_revenue REAL, prev_ds TEXT);\n'], None, autocommit=False, split=True)


@dg.asset(
    key=['daily_sql_report', 'stage', 'record_window'],
    group_name='daily_sql_report',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'sql': ''},
    deps=[dg.AssetKey(['daily_sql_report', 'stage', 'create_tables'])],
    retry_policy=dg.RetryPolicy(max_retries=1, delay=10),
    metadata={'airflow_dag': 'daily_sql_report', 'airflow_task': 'stage.record_window', 'airflow_operator': 'SqlQuery'},
    kinds={'sql'},
)
def t_stage_record_window(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'daily_sql_report', 'stage.record_window', {}, {})
    sql_run(context, 'reporting_sqlite', [render(ctx, "-- One row per run: what the scheduler said the window was.\nINSERT OR REPLACE INTO run_windows (ds, prev_ds, next_ds, execution_date, ds_nodash, week_ago)\nVALUES ('{{ ds }}', '{{ prev_ds }}', '{{ next_ds }}', '{{ execution_date }}', '{{ ds_nodash }}', '{{ macros.ds_add(ds, -7) }}')\n")], None, autocommit=False, split=False)


def _af_stage_load_orders(ds: str, **_):
    rows = fetch_orders(pendulum.parse(ds).date())
    with sqlite3.connect(BaseHook.get_connection("reporting_sqlite").host) as con:
        con.execute("DELETE FROM orders WHERE ds = ?", (ds,))
        con.executemany(
            "INSERT INTO orders (ds, order_id, sku, quantity, unit_price, status) VALUES (?, ?, ?, ?, ?, ?)",
            [(ds, r["order_id"], r["sku"], r["quantity"], r["unit_price"], r["status"]) for r in rows],
        )
    return len(rows)


@dg.asset(
    key=['daily_sql_report', 'stage', 'load_orders'],
    group_name='daily_sql_report',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'sql': ''},
    deps=[dg.AssetKey(['daily_sql_report', 'stage', 'create_tables'])],
    retry_policy=dg.RetryPolicy(max_retries=1, delay=10),
    metadata={'airflow_dag': 'daily_sql_report', 'airflow_task': 'stage.load_orders', 'airflow_operator': 'PythonOperator'},
    kinds={'python'},
)
def t_stage_load_orders(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'daily_sql_report', 'stage.load_orders', {}, {})
    call_with_context(_af_stage_load_orders, [], {}, ctx)


@dg.asset(
    key=['daily_sql_report', 'summarize_day'],
    group_name='daily_sql_report',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'sql': ''},
    deps=[dg.AssetKey(['daily_sql_report', 'stage', 'load_orders']), dg.AssetKey(['daily_sql_report', 'stage', 'record_window'])],
    retry_policy=dg.RetryPolicy(max_retries=1, delay=10),
    metadata={'airflow_dag': 'daily_sql_report', 'airflow_task': 'summarize_day', 'airflow_operator': 'SqlQuery'},
    kinds={'sql'},
)
def t_summarize_day(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'daily_sql_report', 'summarize_day', {}, {})
    sql_run(context, 'reporting_sqlite', [render(ctx, "INSERT OR REPLACE INTO daily_summary (ds, orders, units, paid_revenue, prev_ds)\nSELECT '{{ ds }}', count(*), sum(quantity), round(sum(CASE WHEN status = 'paid' THEN quantity * unit_price ELSE 0 END), 2), '{{ prev_ds }}'\nFROM orders\nWHERE ds = '{{ ds }}'\n")], None, autocommit=False, split=False)


daily_sql_report_job = dg.define_asset_job('daily_sql_report', selection=[dg.AssetKey(k) for k in [['daily_sql_report', 'stage', 'create_tables'], ['daily_sql_report', 'stage', 'record_window'], ['daily_sql_report', 'stage', 'load_orders'], ['daily_sql_report', 'summarize_day']]])


@dg.run_status_sensor(name='daily_sql_report_on_failure_callback', run_status=dg.DagsterRunStatus.FAILURE, monitored_jobs=[daily_sql_report_job], default_status=dg.DefaultSensorStatus.RUNNING)
def daily_sql_report_on_failure_callback(context):
    af_dag_callbacks(context, 'daily_sql_report', 'failed', [_af_dagcb_daily_sql_report_failure_0], first_task='stage.create_tables')

daily_sql_report_schedule = airflow_schedule('daily_sql_report_schedule', daily_sql_report_job, '0 0 * * *', 'UTC', 'data_interval')
