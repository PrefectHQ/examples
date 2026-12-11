"""What does a broken column affect? Walk the column lineage Dagster recorded.

    uv run python impact.py raw/service_requests closed_date

Every dbt model materialized with `include_metadata: [column_metadata]`, and
every Python asset that attaches `dagster/column_lineage`, records which
upstream columns each of its columns is built from. This script reads that
metadata from the Dagster instance in DAGSTER_HOME, follows it downstream from
one column, and then adds the assets that depend on an affected asset but
record no column lineage (the external dashboard and sheet).

The hosted Dagster UI draws the same graph on each asset's lineage tab. This script
is for the terminal, for CI, or for open source Dagster.
"""

import sys
from collections import defaultdict, deque

import dagster as dg

from nyc_311_lineage.definitions import defs


def column_edges(
    instance: dg.DagsterInstance, keys: list[dg.AssetKey]
) -> dict[tuple[dg.AssetKey, str], set[tuple[dg.AssetKey, str]]]:
    """Map each (asset, column) to the downstream (asset, column) pairs built from it."""
    downstream: dict[tuple[dg.AssetKey, str], set[tuple[dg.AssetKey, str]]] = defaultdict(set)
    for key in keys:
        event = instance.get_latest_materialization_event(key)
        if event is None or event.asset_materialization is None:
            continue
        lineage = event.asset_materialization.metadata.get("dagster/column_lineage")
        if lineage is None:
            continue
        for column, deps in lineage.value.deps_by_column.items():
            for dep in deps:
                downstream[(dep.asset_key, dep.column_name)].add((key, column))
    return downstream


def main(asset: str, column: str) -> None:
    graph = defs().resolve_asset_graph()
    start = (dg.AssetKey.from_user_string(asset), column)

    with dg.DagsterInstance.get() as instance:
        edges = column_edges(instance, list(graph.get_all_asset_keys()))

    if start not in edges:
        sys.exit(
            f"No recorded column lineage reads {asset}.{column}. "
            "Materialize the project first (see the README)."
        )

    # Breadth-first through the column graph.
    affected_columns: dict[dg.AssetKey, set[str]] = defaultdict(set)
    queue = deque([start])
    seen = {start}
    while queue:
        node = queue.popleft()
        for child in edges.get(node, ()):
            if child not in seen:
                seen.add(child)
                affected_columns[child[0]].add(child[1])
                queue.append(child)

    # Assets that record no column lineage inherit impact from their parents.
    affected_assets = set(affected_columns)
    frontier = deque(affected_assets)
    asset_only: set[dg.AssetKey] = set()
    while frontier:
        for child in graph.get(frontier.popleft()).child_keys:
            if child not in affected_assets and not edges_mention(edges, child):
                affected_assets.add(child)
                asset_only.add(child)
                frontier.append(child)

    all_downstream = descendants(graph, start[0])
    unaffected = sorted(k.to_user_string() for k in all_downstream - affected_assets)

    print(f"\nColumns built from {asset}.{column}:\n")
    for key in sorted(affected_columns, key=lambda k: k.to_user_string()):
        print(f"  {key.to_user_string():48} {', '.join(sorted(affected_columns[key]))}")
    for key in sorted(asset_only, key=lambda k: k.to_user_string()):
        owners = ", ".join(graph.get(key).owners) or "no owner"
        print(f"  {key.to_user_string():48} (whole asset, {owners})")

    print(f"\nDownstream of {asset} but not built from {column} ({len(unaffected)}):\n")
    for key in unaffected:
        print(f"  {key}")
    print()


def descendants(graph, key: dg.AssetKey) -> set[dg.AssetKey]:
    found: set[dg.AssetKey] = set()
    queue = deque([key])
    while queue:
        for child in graph.get(queue.popleft()).child_keys:
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def edges_mention(edges, key: dg.AssetKey) -> bool:
    return any(child_key == key for children in edges.values() for child_key, _ in children)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
