"""Converted from Airflow DAG `warehouse_audit` (warehouse_audit.py) by convert_ir.py.

NOTE: task callbacks: on_execute_callback is called at the start of each attempt; on_success/on_failure/on_retry through a wrapper around each graph op (`af_task_callbacks`, on_skipped too); ti.state is set to 'running', 'success', 'failed' or 'up_for_retry' (Airflow's own transient states such as 'scheduled' are not reproduced); notifier instances run through a plain `BaseNotifier` shim (their template_fields are not rendered)
NOTE: the graph asset is triggered by an automation condition on duckdb/warehouse/raw_orders (a graph asset cannot declare dependencies, so the lineage edge from those assets is not drawn)
NOTE: dynamic task mapping became dynamic outputs inside one graph asset: the whole DAG runs as one Dagster run, mapped tasks are mapped ops and a task after them receives the collected list. Differences from Airflow: retries and pools apply per op; individual tasks cannot be re-run on their own (the asset is the unit), and an empty list skips the mapped step and gives the next step an empty list.
NOTE: callables use Connection / BaseHook.get_connection through an environment shim: it reads AIRFLOW_CONN_<CONN_ID> (a URI or JSON, as Airflow's environment backend does) and raises AirflowNotFoundException naming the variable when it is not set; the Dagster-native form is a ConfigurableResource fed from EnvVar

Schedule semantics: tasks converted here use no date values, so a plain cron schedule is exact for Airflow 3 (trigger timetable) and Airflow 2 (data-interval timetable).
"""
import itertools
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import json
import os
class MetadataConfigOperator(BaseOperator):
    """Read a Variable and a Connection straight from the metadata DB.

    Older estates do this to read many settings in one query, or to read a
    Connection field the hook API doesn't expose.
    """

    def __init__(self, *, variable_key: str, conn_id: str, **kwargs):
        super().__init__(**kwargs)
        self.variable_key = variable_key
        self.conn_id = conn_id

    @provide_session
    def execute(self, context, session=None):
        var = session.query(Variable).filter(Variable.key == self.variable_key).one()
        conn = session.query(Connection).filter(Connection.conn_id == self.conn_id).one()
        config = {"variable": var.val, "conn_type": conn.conn_type, "conn_host": conn.host}
        self.log.info("config from metadata DB: %s", config)
        return config
import duckdb
class OrderCountOperator(BaseOperator):
    """Count rows in a DuckDB table, optionally filtered by a templated WHERE clause."""

    template_fields = ("table", "where")
    ui_color = "#e8f1fb"

    def __init__(self, *, table: str, where: str | None = None, conn_id: str = "warehouse_duckdb", **kwargs):
        super().__init__(**kwargs)
        self.table = table
        self.where = where
        self.conn_id = conn_id

    def execute(self, context):
        path = BaseHook.get_connection(self.conn_id).host
        sql = f"SELECT count(*) FROM {self.table}" + (f" WHERE {self.where}" if self.where else "")
        with duckdb.connect(path, read_only=True) as con:
            n = con.execute(sql).fetchone()[0]
        self.log.info("%s -> %s rows", sql, n)
        return n

def _af_cb__record_failure(context):
    """on_failure_callback: append an alert line (stand-in for a Slack/PagerDuty call)."""
    ti = context["task_instance"]
    alerts = os.path.join(Variable.get("report_dir"), "alerts.jsonl")
    os.makedirs(os.path.dirname(alerts), exist_ok=True)
    with open(alerts, "a") as f:
        f.write(json.dumps({"dag_id": ti.dag_id, "task_id": ti.task_id, "run_id": ti.run_id, "error": str(context.get("exception"))}) + "\n")

af_triggers('warehouse_audit', {'duckdb://warehouse/raw.orders': ['duckdb', 'warehouse', 'raw_orders']})


@dg.op(name='warehouse_audit__read_config', retry_policy=dg.RetryPolicy(max_retries=2, delay=20))
def op_read_config(context: dg.OpExecutionContext):
    def _run():
        def _cb_run():
            ctx = af_context(context, 'warehouse_audit', 'read_config', {}, {})
            op = MetadataConfigOperator(task_id='read_config', **{'conn_id': 'warehouse_duckdb', 'variable_key': 'revenue_alert_threshold'})
            return run_operator(op, ctx)
        return af_task_callbacks(context, _cb_run, 'warehouse_audit', 'read_config', {}, 2, {'on_failure_callback': [_af_cb__record_failure]})
    return af_guard(context, _run, 2, 20)


def _af_describe_warehouse(**_):
    conn = BaseHook.get_connection("warehouse_duckdb")
    exists = os.path.exists(conn.host)
    print(f"warehouse_duckdb: type={conn.conn_type} host={conn.host} exists={exists}")
    if not exists:
        raise AirflowException(f"warehouse file missing: {conn.host}")
    return conn.host


@dg.op(name='warehouse_audit__describe_warehouse', retry_policy=dg.RetryPolicy(max_retries=2, delay=20))
def op_describe_warehouse(context: dg.OpExecutionContext):
    def _run():
        def _cb_run():
            ctx = af_context(context, 'warehouse_audit', 'describe_warehouse', {}, {})
            return call_with_context(_af_describe_warehouse, [], {}, ctx)
        return af_task_callbacks(context, _cb_run, 'warehouse_audit', 'describe_warehouse', {}, 2, {'on_failure_callback': [_af_cb__record_failure]})
    return af_guard(context, _run, 2, 20)


@dg.op(name='warehouse_audit__count_raw_orders', retry_policy=dg.RetryPolicy(max_retries=2, delay=20))
def op_count_raw_orders(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'count_raw_orders')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    def _run():
        def _cb_run():
            ctx = af_context(context, 'warehouse_audit', 'count_raw_orders', {}, {'describe_warehouse': in_0})
            op = OrderCountOperator(task_id='count_raw_orders', **{'conn_id': 'warehouse_duckdb', 'table': 'raw.orders', 'where': None})
            return run_operator(op, ctx)
        return af_task_callbacks(context, _cb_run, 'warehouse_audit', 'count_raw_orders', {}, 2, {'on_failure_callback': [_af_cb__record_failure]})
    return af_guard(context, _run, 2, 20)


@dg.op(name='warehouse_audit__count_paid_orders', retry_policy=dg.RetryPolicy(max_retries=2, delay=20))
def op_count_paid_orders(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'count_paid_orders')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    def _run():
        def _cb_run():
            ctx = af_context(context, 'warehouse_audit', 'count_paid_orders', {}, {'describe_warehouse': in_0})
            op = OrderCountOperator(task_id='count_paid_orders', **{'conn_id': 'warehouse_duckdb', 'table': 'raw.orders', 'where': "status = 'paid'"})
            return run_operator(op, ctx)
        return af_task_callbacks(context, _cb_run, 'warehouse_audit', 'count_paid_orders', {}, 2, {'on_failure_callback': [_af_cb__record_failure]})
    return af_guard(context, _run, 2, 20)


def _af_probe_partner_feed(ds: str, **_):
    """Optional partner feed. Missing most days; the audit still publishes."""
    path = f"/opt/airflow/data/partner/feed_{ds}.csv"
    if not os.path.exists(path):
        raise AirflowException(f"partner feed not delivered: {path}")
    return path


@dg.op(name='warehouse_audit__probe_partner_feed')
def op_probe_partner_feed(context: dg.OpExecutionContext):
    def _run():
        def _cb_run():
            ctx = af_context(context, 'warehouse_audit', 'probe_partner_feed', {}, {})
            return call_with_context(_af_probe_partner_feed, [], {}, ctx)
        return af_task_callbacks(context, _cb_run, 'warehouse_audit', 'probe_partner_feed', {}, 0, {'on_failure_callback': [_af_cb__record_failure]})
    return af_guard(context, _run, 0, 20)


def _af_publish_audit(ds: str, ti, **_):
    report = {
        "ds": ds,
        "config": ti.xcom_pull(task_ids="read_config"),
        "raw_rows": ti.xcom_pull(task_ids="count_raw_orders"),
        "paid_rows": ti.xcom_pull(task_ids="count_paid_orders"),
        "warehouse": ti.xcom_pull(task_ids="describe_warehouse"),
        "partner_feed": ti.xcom_pull(task_ids="probe_partner_feed"),
    }
    out = os.path.join(Variable.get("report_dir"), f"audit_{ds}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump(report, f, indent=2, default=str)
    print(json.dumps(report, default=str))


@dg.op(name='warehouse_audit__publish_audit', retry_policy=dg.RetryPolicy(max_retries=2, delay=20))
def op_publish_audit(context: dg.OpExecutionContext, in_0, in_1, in_2, in_3, pl_0):
    skip = af_gate(context, 'all_done', [in_0, in_1, in_2, in_3], 'publish_audit')
    if skip is not None:
        return skip
    in_0, in_1, in_2, in_3 = af_data(in_0), af_data(in_1), af_data(in_2), af_data(in_3)
    def _run():
        def _cb_run():
            ctx = af_context(context, 'warehouse_audit', 'publish_audit', {}, {'count_paid_orders': in_0, 'count_raw_orders': in_1, 'probe_partner_feed': in_2, 'read_config': in_3, 'describe_warehouse': pl_0}, keys={'describe_warehouse': ['warehouse_audit', 'describe_warehouse'], 'count_paid_orders': ['warehouse_audit', 'count_paid_orders'], 'count_raw_orders': ['warehouse_audit', 'count_raw_orders'], 'probe_partner_feed': ['warehouse_audit', 'probe_partner_feed'], 'read_config': ['warehouse_audit', 'read_config']})
            return call_with_context(_af_publish_audit, [], {}, ctx)
        return af_task_callbacks(context, _cb_run, 'warehouse_audit', 'publish_audit', {}, 2, {'on_failure_callback': [_af_cb__record_failure]})
    return af_guard(context, _run, 2, 20)


@dg.op(name='warehouse_audit__finish')
def op_finish(context, in_0, in_1, in_2, in_3, in_4, in_5):
    af_finish(context, {'read_config': in_0, 'describe_warehouse': in_1, 'count_raw_orders': in_2, 'count_paid_orders': in_3, 'probe_partner_feed': in_4, 'publish_audit': in_5}, leaves=['publish_audit'])


@dg.graph(name='warehouse_audit_graph_body', out={'o0': dg.GraphOut(), 'o1': dg.GraphOut(), 'o2': dg.GraphOut(), 'o3': dg.GraphOut(), 'o4': dg.GraphOut(), 'o5': dg.GraphOut(), 'o_run_check': dg.GraphOut()})
def warehouse_audit_graph_body():
    v0 = op_read_config()
    v1 = op_describe_warehouse()
    v2 = op_count_raw_orders(v1)
    v3 = op_count_paid_orders(v1)
    v4 = op_probe_partner_feed()
    v5 = op_publish_audit(v3, v2, v4, v0, v1)
    fin = op_finish(v0, v1, v2, v3, v4, v5)
    return {'o0': v0, 'o1': v1, 'o2': v2, 'o3': v3, 'o4': v4, 'o5': v5, 'o_run_check': fin}


warehouse_audit_graph = dg.AssetsDefinition.from_graph(
    warehouse_audit_graph_body,
    group_name='warehouse_audit',
    keys_by_output_name={
        'o0': dg.AssetKey(['warehouse_audit', 'read_config']),
        'o1': dg.AssetKey(['warehouse_audit', 'describe_warehouse']),
        'o2': dg.AssetKey(['warehouse_audit', 'count_raw_orders']),
        'o3': dg.AssetKey(['warehouse_audit', 'count_paid_orders']),
        'o4': dg.AssetKey(['warehouse_audit', 'probe_partner_feed']),
        'o5': dg.AssetKey(['warehouse_audit', 'publish_audit']),
        'o_run_check': dg.AssetKey(['warehouse_audit', 'run_check']),
    },
    internal_asset_deps={
        'o0': set(),
        'o1': set(),
        'o2': {dg.AssetKey(['warehouse_audit', 'describe_warehouse'])},
        'o3': {dg.AssetKey(['warehouse_audit', 'describe_warehouse'])},
        'o4': set(),
        'o5': {dg.AssetKey(['warehouse_audit', 'count_paid_orders']), dg.AssetKey(['warehouse_audit', 'count_raw_orders']), dg.AssetKey(['warehouse_audit', 'probe_partner_feed']), dg.AssetKey(['warehouse_audit', 'read_config'])},
        'o_run_check': {dg.AssetKey(['warehouse_audit', 'read_config']), dg.AssetKey(['warehouse_audit', 'describe_warehouse']), dg.AssetKey(['warehouse_audit', 'count_raw_orders']), dg.AssetKey(['warehouse_audit', 'count_paid_orders']), dg.AssetKey(['warehouse_audit', 'probe_partner_feed']), dg.AssetKey(['warehouse_audit', 'publish_audit'])},
    },
    metadata_by_output_name={
        'o0': {'airflow_dag': 'warehouse_audit', 'airflow_task': 'read_config', 'airflow_operator': 'MetadataConfigOperator'},
        'o1': {'airflow_dag': 'warehouse_audit', 'airflow_task': 'describe_warehouse', 'airflow_operator': 'PythonOperator'},
        'o2': {'airflow_dag': 'warehouse_audit', 'airflow_task': 'count_raw_orders', 'airflow_operator': 'OrderCountOperator'},
        'o3': {'airflow_dag': 'warehouse_audit', 'airflow_task': 'count_paid_orders', 'airflow_operator': 'OrderCountOperator'},
        'o4': {'airflow_dag': 'warehouse_audit', 'airflow_task': 'probe_partner_feed', 'airflow_operator': 'PythonOperator'},
        'o5': {'airflow_dag': 'warehouse_audit', 'airflow_task': 'publish_audit', 'airflow_operator': 'PythonOperator'},
    },
    tags_by_output_name={
        'o0': {'dagster/kind/python': '', 'audit': '', 'ecommerce': ''},
        'o1': {'dagster/kind/python': '', 'audit': '', 'ecommerce': ''},
        'o2': {'dagster/kind/python': '', 'audit': '', 'ecommerce': ''},
        'o3': {'dagster/kind/python': '', 'audit': '', 'ecommerce': ''},
        'o4': {'dagster/kind/python': '', 'audit': '', 'ecommerce': ''},
        'o5': {'dagster/kind/python': '', 'audit': '', 'ecommerce': ''},
        'o_run_check': {'dagster/kind/python': ''},
    },
    owners_by_output_name={
        'o0': ['team:data-eng'],
        'o1': ['team:data-eng'],
        'o2': ['team:data-eng'],
        'o3': ['team:data-eng'],
        'o4': ['team:data-eng'],
        'o5': ['team:data-eng'],
    },
    descriptions_by_output_name={
        'o4': 'Optional partner feed. Missing most days; the audit still publishes.',
    },
    automation_conditions_by_output_name={
        'o0': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'raw_orders']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o1': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'raw_orders']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o2': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'raw_orders']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o3': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'raw_orders']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o4': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'raw_orders']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress()),
        'o5': (dg.AutomationCondition.asset_matches(dg.AssetKey(['duckdb', 'warehouse', 'raw_orders']), dg.AutomationCondition.newly_updated()).since_last_handled() & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress())
    },
)


warehouse_audit_job = dg.define_asset_job('warehouse_audit', selection=[dg.AssetKey(k) for k in [['warehouse_audit', 'read_config'], ['warehouse_audit', 'count_raw_orders'], ['warehouse_audit', 'count_paid_orders'], ['warehouse_audit', 'describe_warehouse'], ['warehouse_audit', 'probe_partner_feed'], ['warehouse_audit', 'publish_audit'], ['warehouse_audit', 'run_check']]])
