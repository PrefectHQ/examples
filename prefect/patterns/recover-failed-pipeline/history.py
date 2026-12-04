"""Inspect run history with the Prefect Python client.

Answers the questions you ask after a failure:

- Which runs of this pipeline failed recently?
- Inside one run, which task failed, how many attempts did it take, and which
  steps finished or were loaded from cache?
- What states did the run pass through, and when?
- How many runs ended in each state over the last day?
- How have the model metrics moved from run to run?

Run it against the server the deployment runs on:

    python history.py              # newest run of train-churn-models
    python history.py <flow-run-id>
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta

from prefect import get_client
from prefect.client.schemas.filters import (
    ArtifactFilter,
    ArtifactFilterKey,
    FlowFilter,
    FlowFilterName,
    FlowRunFilter,
    FlowRunFilterId,
    FlowRunFilterState,
    FlowRunFilterStateType,
)
from prefect.client.schemas.objects import StateType
from prefect.client.schemas.sorting import ArtifactSort, FlowRunSort, TaskRunSort
from prefect.settings import PREFECT_UI_URL

FLOW_NAME = "train-churn-models"
METRICS_KEY = "churn-model-metrics"


def _fmt(ts: datetime | None) -> str:
    return ts.astimezone().strftime("%H:%M:%S") if ts else "-"


async def failed_runs(client, limit: int = 5):
    """Runs of this flow that ended Failed or Crashed, newest first."""
    return await client.read_flow_runs(
        flow_filter=FlowFilter(name=FlowFilterName(any_=[FLOW_NAME])),
        flow_run_filter=FlowRunFilter(
            state=FlowRunFilterState(
                type=FlowRunFilterStateType(any_=[StateType.FAILED, StateType.CRASHED])
            )
        ),
        sort=FlowRunSort.START_TIME_DESC,
        limit=limit,
    )


async def task_runs_for(client, flow_run_id):
    """Every task run in one flow run, with its final state and attempt count."""
    return await client.read_task_runs(
        flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=[flow_run_id])),
        sort=TaskRunSort.EXPECTED_START_TIME_ASC,
    )


async def state_counts(client, hours: int = 24) -> dict[str, int]:
    """Flow run counts by state over a window, from POST /flow_runs/history.

    This is the endpoint behind the run-history bar chart in the Prefect UI.
    Use it for dashboards and failure-rate alerts rather than paging
    through every run.
    """
    end = datetime.now(UTC)
    response = await client.request(
        "POST",
        "/flow_runs/history",
        json={
            "history_start": (end - timedelta(hours=hours)).isoformat(),
            "history_end": end.isoformat(),
            "history_interval_seconds": hours * 3600,
            "flows": {"name": {"any_": [FLOW_NAME]}},
        },
    )
    counts: dict[str, int] = {}
    for interval in response.json():
        for state in interval["states"]:
            counts[state["state_name"]] = (
                counts.get(state["state_name"], 0) + state["count_runs"]
            )
    return counts


def attempt_summary(task_runs) -> list[tuple[int, float, int, int]]:
    """Per flow-run attempt: wall-clock seconds from its first task start to its
    last task end, and how many of its task runs executed rather than loading
    from cache."""
    summary = []
    for attempt in sorted({tr.flow_run_run_count for tr in task_runs}):
        runs = [tr for tr in task_runs if tr.flow_run_run_count == attempt]
        starts = [tr.start_time for tr in runs if tr.start_time]
        ends = [tr.end_time for tr in runs if tr.end_time]
        if starts and ends:
            executed = sum(tr.state.name != "Cached" for tr in runs)
            seconds = (max(ends) - min(starts)).total_seconds()
            summary.append((attempt, seconds, executed, len(runs)))
    return summary


async def metrics_history(client, limit: int = 10):
    """Every version of the metrics table artifact, newest first.

    Each run's `evaluate` writes the same key, so this is the model's history
    rather than the pipeline's: when a segment's AUC or churn rate moved, and
    which flow run moved it.
    """
    return await client.read_artifacts(
        artifact_filter=ArtifactFilter(key=ArtifactFilterKey(any_=[METRICS_KEY])),
        sort=ArtifactSort.CREATED_DESC,
        limit=limit,
    )


async def main(flow_run_id: str | None = None) -> None:
    async with get_client() as client:
        print(f"Failed runs of {FLOW_NAME}:")
        for run in await failed_runs(client):
            print(
                f"  {run.id}  {run.name:<22} {_fmt(run.start_time)}  {run.state.message}"
            )

        if flow_run_id:
            run = await client.read_flow_run(flow_run_id)
        else:
            latest = await client.read_flow_runs(
                flow_filter=FlowFilter(name=FlowFilterName(any_=[FLOW_NAME])),
                sort=FlowRunSort.START_TIME_DESC,
                limit=1,
            )
            if not latest:
                print("No runs yet. Run pipeline.py first.")
                return
            run = latest[0]

        print(
            f"\nFlow run {run.name} ({run.id}): {run.state.name}, attempt {run.run_count}"
        )
        if ui := PREFECT_UI_URL.value():
            # The self-hosted server's V2 UI lives under /v2; V1 goes away in 3.10.
            print(f"  {ui}/v2/runs/flow-run/{run.id}")
        # flow_run_run_count says which attempt of the flow run a task run
        # belongs to; run_count is how many times that task run executed,
        # automatic retries included.
        # total_run_time is the time the task spent running, retries included;
        # a Cached task run spends almost none.
        task_runs = sorted(
            await task_runs_for(client, run.id),
            key=lambda tr: (
                tr.flow_run_run_count,
                tr.start_time or tr.expected_start_time,
            ),
        )
        print(
            f"  {'flow attempt':>12}  {'task run':<22} {'state':<10} {'tries':>5} {'seconds':>8}"
        )
        for tr in task_runs:
            print(
                f"  {tr.flow_run_run_count:>12}  {tr.name:<22} {tr.state.name:<10}"
                f" {tr.run_count:>5} {tr.total_run_time.total_seconds():>8.1f}"
            )

        print()
        for attempt, seconds, executed, total in attempt_summary(task_runs):
            print(
                f"  Attempt {attempt}: {seconds:.1f}s, {executed} of {total} task runs executed"
            )

        print("\n  State history:")
        for state in await client.read_flow_run_states(run.id):
            print(
                f"    {_fmt(state.timestamp)}  {state.name:<10} {state.message or ''}"
            )

        print(
            f"\nRuns of {FLOW_NAME} in the last 24 hours by state: {await state_counts(client)}"
        )

        versions = await metrics_history(client)
        if versions:
            print(f"\nHistory of the '{METRICS_KEY}' artifact:")
            for artifact in versions:
                # Table artifacts store their rows as a JSON string.
                rows = json.loads(artifact.data)
                auc = "  ".join(f"{r['segment']}={r['auc']:.3f}" for r in rows)
                print(
                    f"  {_fmt(artifact.created)}  {rows[0]['flow_run'] if rows else '':<20} AUC {auc}"
                )


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
