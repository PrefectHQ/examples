"""Converted from Airflow DAG `transform_orders` (transform_orders.py) by convert_ir.py.

NOTE: callables use Connection / BaseHook.get_connection through an environment shim: it reads AIRFLOW_CONN_<CONN_ID> (a URI or JSON, as Airflow's environment backend does) and raises AirflowNotFoundException naming the variable when it is not set; the Dagster-native form is a ConfigurableResource fed from EnvVar

Schedule semantics: tasks converted here use no date values, so a plain cron schedule is exact for Airflow 3 (trigger timetable) and Airflow 2 (data-interval timetable).
"""
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import duckdb
def _warehouse() -> str:
    return BaseHook.get_connection("warehouse_duckdb").host

af_triggers('transform_orders', {'duckdb://warehouse/raw.orders': ['duckdb', 'warehouse', 'raw_orders']})


def _af_clean_orders() -> dict:
    with duckdb.connect(_warehouse()) as con:
        df = con.execute("SELECT * FROM raw.orders").df()
        before = len(df)
        df = df[df["status"] == "paid"].drop_duplicates("order_id")
        df["revenue"] = df["quantity"] * df["unit_price"]
        con.execute("CREATE SCHEMA IF NOT EXISTS staging")
        con.execute("CREATE OR REPLACE TABLE staging.orders_clean AS SELECT * FROM df")
    return {"rows_in": before, "rows_out": len(df)}


@dg.asset(
    key=['transform_orders', 'clean_orders'],
    group_name='transform_orders',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'transform': ''},
    deps=[dg.AssetKey(['duckdb', 'warehouse', 'raw_orders'])],
    automation_condition=dg.AutomationCondition.eager(),
    retry_policy=dg.RetryPolicy(max_retries=1, delay=300),
    metadata={'airflow_dag': 'transform_orders', 'airflow_task': 'clean_orders', 'airflow_operator': '_PythonDecoratedOperator'},
    kinds={'python'},
)
def t_clean_orders(
    context: dg.AssetExecutionContext,
):
    return _af_clean_orders()


def _af_build_daily_revenue(stats: dict) -> int:
    print(f"cleaning kept {stats['rows_out']}/{stats['rows_in']} rows")
    with duckdb.connect(_warehouse()) as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS marts")
        con.execute(
            """CREATE OR REPLACE TABLE marts.daily_revenue AS
               SELECT order_date, sum(revenue) AS revenue, count(*) AS orders
               FROM staging.orders_clean GROUP BY 1 ORDER BY 1"""
        )
        return con.execute("SELECT count(*) FROM marts.daily_revenue").fetchone()[0]


@dg.asset(
    key=['duckdb', 'warehouse', 'marts_daily_revenue'],
    group_name='transform_orders',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'transform': ''},
    ins={'in_0': dg.AssetIn(key=['transform_orders', 'clean_orders'])},
    automation_condition=dg.AutomationCondition.eager(),
    retry_policy=dg.RetryPolicy(max_retries=1, delay=300),
    metadata={'airflow_dag': 'transform_orders', 'airflow_task': 'build_daily_revenue', 'airflow_operator': '_PythonDecoratedOperator'},
    kinds={'python'},
)
def t_build_daily_revenue(
    context: dg.AssetExecutionContext,
    in_0,
) -> None:
    _af_build_daily_revenue(in_0)


def _af_build_customer_ltv(stats: dict) -> int:
    with duckdb.connect(_warehouse()) as con:
        df = con.execute("SELECT * FROM staging.orders_clean").df()
        ltv = df.groupby("customer_id", as_index=False).agg(
            lifetime_revenue=("revenue", "sum"), orders=("order_id", "nunique")
        )
        con.execute("CREATE SCHEMA IF NOT EXISTS marts")
        con.execute("CREATE OR REPLACE TABLE marts.customer_ltv AS SELECT * FROM ltv")
        return len(ltv)


@dg.asset(
    key=['duckdb', 'warehouse', 'marts_customer_ltv'],
    group_name='transform_orders',
    owners=['team:analytics'],
    tags={'ecommerce': '', 'transform': ''},
    ins={'in_0': dg.AssetIn(key=['transform_orders', 'clean_orders'])},
    automation_condition=dg.AutomationCondition.eager(),
    retry_policy=dg.RetryPolicy(max_retries=1, delay=300),
    metadata={'airflow_dag': 'transform_orders', 'airflow_task': 'build_customer_ltv', 'airflow_operator': '_PythonDecoratedOperator'},
    kinds={'python'},
)
def t_build_customer_ltv(
    context: dg.AssetExecutionContext,
    in_0,
) -> None:
    _af_build_customer_ltv(in_0)


chk_clean_orders_value = returned_value_check(['transform_orders', 'clean_orders'])


transform_orders_job = dg.define_asset_job('transform_orders', selection=[dg.AssetKey(k) for k in [['transform_orders', 'clean_orders'], ['duckdb', 'warehouse', 'marts_daily_revenue'], ['duckdb', 'warehouse', 'marts_customer_ltv']]])
