"""Converted from Airflow DAG `revenue_report` (revenue_report.py) by convert_ir.py.

NOTE: the graph asset is triggered by an automation condition on duckdb/warehouse/marts_daily_revenue, duckdb/warehouse/marts_customer_ltv (a graph asset cannot declare dependencies, so the lineage edge from those assets is not drawn)
NOTE: dynamic task mapping became dynamic outputs inside one graph asset: the whole DAG runs as one Dagster run, mapped tasks are mapped ops and a task after them receives the collected list. Differences from Airflow: retries and pools apply per op; individual tasks cannot be re-run on their own (the asset is the unit), and an empty list skips the mapped step and gives the next step an empty list.
NOTE: callables use Connection / BaseHook.get_connection through an environment shim: it reads AIRFLOW_CONN_<CONN_ID> (a URI or JSON, as Airflow's environment backend does) and raises AirflowNotFoundException naming the variable when it is not set; the Dagster-native form is a ConfigurableResource fed from EnvVar

Schedule semantics: tasks converted here use no date values, so a plain cron schedule is exact for Airflow 3 (trigger timetable) and Airflow 2 (data-interval timetable).
"""
import itertools
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import duckdb
import json
import os

af_triggers('revenue_report', {'duckdb://warehouse/marts.daily_revenue': ['duckdb', 'warehouse', 'marts_daily_revenue'], 'duckdb://warehouse/marts.customer_ltv': ['duckdb', 'warehouse', 'marts_customer_ltv']})


def _af_check_revenue_threshold(**_):
    threshold = float(Variable.get("revenue_alert_threshold", default_var=10000))
    with duckdb.connect(BaseHook.get_connection("warehouse_duckdb").host, read_only=True) as con:
        latest = con.execute("SELECT revenue FROM marts.daily_revenue ORDER BY order_date DESC LIMIT 1").fetchone()[0]
    print(f"latest revenue={latest} threshold={threshold}")
    return "write_report" if latest >= threshold else "alert_low_revenue"


@dg.op(name='revenue_report__check_revenue_threshold')
def op_check_revenue_threshold(context: dg.OpExecutionContext):
    ctx = af_context(context, 'revenue_report', 'check_revenue_threshold', {}, {})
    return BranchResult(call_with_context(_af_check_revenue_threshold, [], {}, ctx))


def _af_write_report(**_):
    with duckdb.connect(BaseHook.get_connection("warehouse_duckdb").host, read_only=True) as con:
        top = con.execute(
            "SELECT customer_id, lifetime_revenue FROM marts.customer_ltv ORDER BY 2 DESC LIMIT 5"
        ).fetchall()
        rev = con.execute("SELECT * FROM marts.daily_revenue").fetchall()
    out_dir = Variable.get("report_dir")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "revenue_report.json"), "w") as f:
        json.dump({"daily_revenue": [[str(d), r, n] for d, r, n in rev], "top_customers": top}, f, indent=2)


@dg.op(name='revenue_report__write_report')
def op_write_report(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'write_report')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    ctx = af_context(context, 'revenue_report', 'write_report', {}, {'check_revenue_threshold': in_0})
    return call_with_context(_af_write_report, [], {}, ctx)


@dg.op(name='revenue_report__alert_low_revenue')
def op_alert_low_revenue(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'alert_low_revenue')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    return None


@dg.graph(name='revenue_report_graph_body', out={'o0': dg.GraphOut(), 'o1': dg.GraphOut(), 'o2': dg.GraphOut()})
def revenue_report_graph_body():
    v0 = op_check_revenue_threshold()
    v1 = op_write_report(v0)
    v2 = op_alert_low_revenue(v0)
    return {'o0': v0, 'o1': v1, 'o2': v2}


revenue_report_graph = dg.AssetsDefinition.from_graph(
    revenue_report_graph_body,
    group_name='revenue_report',
    keys_by_output_name={
        'o0': dg.AssetKey(['revenue_report', 'check_revenue_threshold']),
        'o1': dg.AssetKey(['revenue_report', 'write_report']),
        'o2': dg.AssetKey(['revenue_report', 'alert_low_revenue']),
    },
    internal_asset_deps={
        'o0': set(),
        'o1': {dg.AssetKey(['revenue_report', 'check_revenue_threshold'])},
        'o2': {dg.AssetKey(['revenue_report', 'check_revenue_threshold'])},
    },
    metadata_by_output_name={
        'o0': {'airflow_dag': 'revenue_report', 'airflow_task': 'check_revenue_threshold', 'airflow_operator': 'BranchPythonOperator'},
        'o1': {'airflow_dag': 'revenue_report', 'airflow_task': 'write_report', 'airflow_operator': 'PythonOperator'},
        'o2': {'airflow_dag': 'revenue_report', 'airflow_task': 'alert_low_revenue', 'airflow_operator': 'EmptyOperator'},
    },
    tags_by_output_name={
        'o0': {'dagster/kind/python': '', 'ecommerce': '', 'report': ''},
        'o1': {'dagster/kind/python': '', 'ecommerce': '', 'report': ''},
        'o2': {'dagster/kind/python': '', 'ecommerce': '', 'report': ''},
    },
    automation_conditions_by_output_name={
        'o0': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'marts_daily_revenue']), dg.AutomationCondition.newly_updated()).since_last_handled() & dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'marts_customer_ltv']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o1': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'marts_daily_revenue']), dg.AutomationCondition.newly_updated()).since_last_handled() & dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'marts_customer_ltv']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o2': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'marts_daily_revenue']), dg.AutomationCondition.newly_updated()).since_last_handled() & dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'marts_customer_ltv']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress())
    },
)


revenue_report_job = dg.define_asset_job('revenue_report', selection=[dg.AssetKey(k) for k in [['revenue_report', 'check_revenue_threshold'], ['revenue_report', 'write_report'], ['revenue_report', 'alert_low_revenue']]])
