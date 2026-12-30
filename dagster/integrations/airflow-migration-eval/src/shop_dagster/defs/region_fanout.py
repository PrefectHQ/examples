"""Converted from Airflow DAG `region_fanout` (region_fanout.py) by convert_ir.py.

NOTE: dynamic task mapping became dynamic outputs inside one graph asset: the whole DAG runs as one Dagster run, mapped tasks are mapped ops and a task after them receives the collected list. Differences from Airflow: retries and pools apply per op; individual tasks cannot be re-run on their own (the asset is the unit), and an empty list skips the mapped step and gives the next step an empty list.
NOTE: the copied code imports the project's own module(s) ['include']: copy them into the Dagster project (they are not pip packages); ['include'] import Airflow, so they were not copied

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import itertools
import dagster as dg

from ..runtime import *  # noqa: F401,F403

import pendulum
from include.regions import orders_for_region


def _af_list_regions() -> list[str]:
    return Variable.get("export_regions", deserialize_json=True)


@dg.op(name='region_fanout__list_regions', retry_policy=dg.RetryPolicy(max_retries=1, delay=10))
def op_list_regions(context: dg.OpExecutionContext):
    return _af_list_regions()


def _af_score_region(region: str, min_orders: int, ds=None) -> dict:
    rows = orders_for_region(pendulum.parse(ds).date(), region)
    revenue = round(sum(r["quantity"] * r["unit_price"] for r in rows if r["status"] == "paid"), 2)
    return {"region": region, "orders": len(rows), "revenue": revenue, "ok": len(rows) >= min_orders}


@dg.op(name='region_fanout__score_region', retry_policy=dg.RetryPolicy(max_retries=1, delay=10))
def op_score_region(context: dg.OpExecutionContext, item):
    if isinstance(item, Skipped):                               # a `.map()` function raised AirflowSkipException for this item: its mapped instance is skipped
        return af_skip(context, False)
    combo = {'region': item}
    ctx = af_context(context, 'region_fanout', 'score_region', {}, {})
    return call_with_context(_af_score_region, [], {**{**{'min_orders': 20}, }, **combo}, ctx)


@dg.op(name='region_fanout__fan_score_region', out=dg.DynamicOut())
def fan_score_region(src_0):
    srcs = [src_0]
    if any(isinstance(x, Skipped) for x in srcs):
        return
    if not all(isinstance(x, (list, tuple)) for x in srcs):
        raise dg.Failure(description='expected a list of items to map over')
    lists = [src_0]
    if not all(isinstance(x, (list, tuple)) for x in lists):
        raise dg.Failure(description='expected a list of items to map over')
    for n, vals in enumerate(itertools.product(*lists)):
        yield dg.DynamicOutput(vals[0], mapping_key=f'i{n}')


@dg.op(name='region_fanout__collect_score_region')
def collect_score_region(context, items):
    return af_collect(context, items)      # an empty expansion skips the task; a skipped instance makes it count as skipped downstream


def _af_summarize(results: list[dict]) -> float:
    for r in results:
        print(r)
    failing = [r["region"] for r in results if not r["ok"]]
    if failing:
        print(f"regions under the order floor: {failing}")
    return round(sum(r["revenue"] for r in results), 2)


@dg.op(name='region_fanout__summarize', retry_policy=dg.RetryPolicy(max_retries=1, delay=10))
def op_summarize(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'summarize')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    return _af_summarize(in_0)


def _af_top_sku(region: str, ds: str, **_) -> str:
    counts: dict[str, int] = {}
    for o in orders_for_region(pendulum.parse(ds).date(), region):
        counts[o["sku"]] = counts.get(o["sku"], 0) + o["quantity"]
    best = max(counts, key=counts.get)
    print(f"{region}: top sku {best} ({counts[best]} units)")
    return best


@dg.op(name='region_fanout__top_sku', retry_policy=dg.RetryPolicy(max_retries=1, delay=10))
def op_top_sku(context: dg.OpExecutionContext, item):
    if isinstance(item, Skipped):                               # a `.map()` function raised AirflowSkipException for this item: its mapped instance is skipped
        return af_skip(context, False)
    combo = {'op_kwargs': item}
    ctx = af_context(context, 'region_fanout', 'top_sku', {}, {})
    return call_with_context(_af_top_sku, list(combo.get('op_args', ())), {**{**{}, }, **combo.get('op_kwargs', {})}, ctx)


@dg.op(name='region_fanout__fan_top_sku', out=dg.DynamicOut())
def fan_top_sku():
    srcs = []
    if any(isinstance(x, Skipped) for x in srcs):
        return
    if not all(isinstance(x, (list, tuple)) for x in srcs):
        raise dg.Failure(description='expected a list of items to map over')
    lists = [[{'region': 'eu'}, {'region': 'us'}, {'region': 'apac'}]]
    if not all(isinstance(x, (list, tuple)) for x in lists):
        raise dg.Failure(description='expected a list of items to map over')
    for n, vals in enumerate(itertools.product(*lists)):
        yield dg.DynamicOutput(vals[0], mapping_key=f'i{n}')


@dg.op(name='region_fanout__collect_top_sku')
def collect_top_sku(context, items):
    return af_collect(context, items)      # an empty expansion skips the task; a skipped instance makes it count as skipped downstream


@dg.graph(name='region_fanout_graph_body', out={'o0': dg.GraphOut(), 'o1': dg.GraphOut(), 'o2': dg.GraphOut(), 'o3': dg.GraphOut()})
def region_fanout_graph_body():
    v0 = op_list_regions()
    d1 = fan_score_region(v0).map(lambda item: op_score_region(item))
    v1 = collect_score_region(d1.collect())
    v2 = op_summarize(v1)
    d3 = fan_top_sku().map(lambda item: op_top_sku(item))
    v3 = collect_top_sku(d3.collect())
    return {'o0': v0, 'o1': v1, 'o2': v2, 'o3': v3}


region_fanout_graph = dg.AssetsDefinition.from_graph(
    region_fanout_graph_body,
    group_name='region_fanout',
    keys_by_output_name={
        'o0': dg.AssetKey(['region_fanout', 'list_regions']),
        'o1': dg.AssetKey(['region_fanout', 'score_region']),
        'o2': dg.AssetKey(['region_fanout', 'summarize']),
        'o3': dg.AssetKey(['region_fanout', 'top_sku']),
    },
    internal_asset_deps={
        'o0': set(),
        'o1': {dg.AssetKey(['region_fanout', 'list_regions'])},
        'o2': {dg.AssetKey(['region_fanout', 'score_region'])},
        'o3': set(),
    },
    metadata_by_output_name={
        'o0': {'airflow_dag': 'region_fanout', 'airflow_task': 'list_regions', 'airflow_operator': '_PythonDecoratedOperator'},
        'o1': {'airflow_dag': 'region_fanout', 'airflow_task': 'score_region', 'airflow_operator': '_PythonDecoratedOperator'},
        'o2': {'airflow_dag': 'region_fanout', 'airflow_task': 'summarize', 'airflow_operator': '_PythonDecoratedOperator'},
        'o3': {'airflow_dag': 'region_fanout', 'airflow_task': 'top_sku', 'airflow_operator': 'PythonOperator'},
    },
    tags_by_output_name={
        'o0': {'dagster/kind/python': '', 'ecommerce': '', 'mapping': ''},
        'o1': {'dagster/kind/python': '', 'ecommerce': '', 'mapping': ''},
        'o2': {'dagster/kind/python': '', 'ecommerce': '', 'mapping': ''},
        'o3': {'dagster/kind/python': '', 'ecommerce': '', 'mapping': ''},
    },
    owners_by_output_name={
        'o0': ['team:data-eng'],
        'o1': ['team:data-eng'],
        'o2': ['team:data-eng'],
        'o3': ['team:data-eng'],
    },
)


region_fanout_job = dg.define_asset_job('region_fanout', selection=[dg.AssetKey(k) for k in [['region_fanout', 'list_regions'], ['region_fanout', 'score_region'], ['region_fanout', 'summarize'], ['region_fanout', 'top_sku']]])

region_fanout_schedule = airflow_schedule('region_fanout_schedule', region_fanout_job, '0 0 * * *', 'UTC', 'data_interval')
