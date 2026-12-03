"""Run the whole story end to end: fail, inspect, recover.

    uv run python main.py

1. Run the pipeline with missing labels for the enterprise segment. The flaky
   source is retried automatically; the missing labels fail the flow run.
2. Inspect the failed run with the Python client.
3. "Backfill" the labels and retry the same flow run with
   `prefect flow-run retry`. Finished tasks load from cache; only the
   enterprise model, evaluation and publish run.
4. Inspect the run again, then check how many times each step really ran.

Uses a throwaway Prefect home in .prefect/ so it never touches your profile.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent.resolve()
# Never send the demo to a real workspace, and never start it pre-broken.
_DROP = {"PREFECT_API_URL", "PREFECT_API_KEY", "BREAK_SEGMENT"}


def _env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env.update(
        PREFECT_HOME=str(HERE / ".prefect"),
        PREFECT_PROFILE="ephemeral",
        PREFECT_SERVER_EPHEMERAL_ENABLED="true",
        DEMO_STATE_DIR=str(HERE / ".demo"),
        **extra,
    )
    return env


def _run(*cmd: str, **extra: str) -> subprocess.CompletedProcess:
    shown = [
        "python" if c == sys.executable else Path(c).name if c.startswith("/") else c
        for c in cmd
    ]
    print(f"\n$ {' '.join(shown)}", flush=True)
    return subprocess.run(cmd, check=False, cwd=HERE, env=_env(**extra), text=True)


def _history(*args: str) -> None:
    _run(sys.executable, "history.py", *args)


def _failed_run_id() -> str:
    os.environ.clear()
    os.environ.update(_env())
    from history import failed_runs

    from prefect import get_client

    async def latest() -> str:
        async with get_client() as client:
            return str((await failed_runs(client, limit=1))[0].id)

    return asyncio.run(latest())


def main() -> int:
    for path in (HERE / ".prefect", HERE / ".demo"):
        shutil.rmtree(path, ignore_errors=True)

    print("1. Run the pipeline. Enterprise churn labels haven't been backfilled yet.")
    first = _run(sys.executable, "pipeline.py", BREAK_SEGMENT="enterprise")
    if first.returncode == 0:
        print("Expected the first run to fail.")
        return 1

    print("\n2. Inspect the failed run.")
    _history()

    print("\n3. The labels have landed. Retry the same flow run.")
    flow_run_id = _failed_run_id()
    retry = _run(
        str(Path(sys.executable).parent / "prefect"),
        "flow-run",
        "retry",
        flow_run_id,
        "--entrypoint",
        "pipeline.py:train_churn_models",
    )
    if retry.returncode != 0:
        return retry.returncode

    print("\n4. Inspect the recovered run.")
    _history(flow_run_id)

    print("\nHow many times each step actually executed across both attempts:")
    executed = {
        counter.stem: int(counter.read_text())
        for counter in sorted((HERE / ".demo").glob("*.count"))
    }
    for step, n in executed.items():
        print(f"  {step:<22} {n}")

    # The point of the example, checked: two transient failures were retried,
    # the retry reran only the enterprise model and the steps after it.
    expected = {
        "load_events": 3,
        "features-self-serve": 1,
        "features-mid-market": 1,
        "features-enterprise": 1,
        "train-self-serve": 1,
        "train-mid-market": 1,
        "train-enterprise": 2,
        "evaluate": 1,
        "publish": 1,
    }
    if executed != expected:
        print(f"Unexpected execution counts. Expected {expected}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
