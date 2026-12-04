"""Run the whole story end to end: fail, inspect, recover, rerun.

    uv run python main.py               # stops the server at the end
    uv run python main.py --keep-server # leaves the UI up to explore

1. Start a local Prefect server and serve the flow as the
   `train-churn-models/nightly` deployment. Churn labels exist for every
   segment except enterprise.
2. Trigger a run of the deployment. The flaky source is retried
   automatically; the missing labels fail the flow run.
3. Inspect the failed run with the Python client.
4. Backfill the enterprise labels and retry the same flow run with
   `prefect flow-run retry`, which is what the Retry button in the UI does.
   The served deployment picks it up. Finished tasks load from cache; only the
   enterprise model, evaluation and publish run.
5. A day of new churn outcomes lands, and a fresh run starts, as tomorrow's
   schedule would. Features load from the cross-run cache; the models retrain
   on the new labels, and the metrics artifact records the change.
6. Day 3's outcomes land and a run with refresh_features=True forces the
   features to rebuild.
7. Inspect the history again, including the metrics artifact's versions, and
   check how many times each step really ran.

Uses a throwaway Prefect home in .prefect/ and its own port, so it never
touches your profile or another server.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent.resolve()
PORT = int(os.environ.get("DEMO_PREFECT_PORT", "4231"))
API_URL = f"http://127.0.0.1:{PORT}/api"
UI_URL = f"http://127.0.0.1:{PORT}"
DEPLOYMENT = "train-churn-models/nightly"
# Each port gets its own Prefect home and demo state, so a second demo on
# another port never touches the history of one left up with --keep-server.
SUFFIX = "" if PORT == 4231 else f"-{PORT}"
PREFECT_HOME = HERE / f".prefect{SUFFIX}"
STATE_DIR = HERE / f".demo{SUFFIX}"
BIN = Path(sys.executable).parent

ENV = {k: v for k, v in os.environ.items() if not k.startswith("PREFECT_")}
ENV.update(
    PREFECT_HOME=str(PREFECT_HOME),
    PREFECT_API_URL=API_URL,
    PREFECT_UI_URL=UI_URL,
    DEMO_STATE_DIR=str(STATE_DIR),
    # The served deployment checks for new runs every 10 seconds by default.
    # Check every second so the demo doesn't spend most of its time waiting.
    PREFECT_RUNNER_POLL_FREQUENCY="1",
)
# Set before prefect is imported, so run_deployment talks to the demo server.
os.environ.clear()
os.environ.update(ENV)


def step(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}", flush=True)


def run(*cmd: str) -> subprocess.CompletedProcess:
    shown = [
        "python"
        if c == sys.executable
        else Path(c).name
        if c.startswith(str(BIN))
        else c
        for c in cmd
    ]
    print(f"\n$ {' '.join(shown)}", flush=True)
    return subprocess.run(cmd, check=False, cwd=HERE, env=ENV, text=True)


def start(*cmd: str, log: str) -> subprocess.Popen:
    out = open(STATE_DIR / log, "w")  # noqa: SIM115
    return subprocess.Popen(
        cmd,
        cwd=HERE,
        env=ENV,
        stdout=out,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def wait_for(check, what: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except Exception:  # noqa: BLE001, S110
            pass
        time.sleep(1)
    raise TimeoutError(f"timed out waiting for {what}")


def server_healthy() -> bool:
    with urllib.request.urlopen(f"{API_URL}/health", timeout=2) as response:
        return response.status == 200


def deployment_ready() -> bool:
    from prefect.client.orchestration import get_client

    with get_client(sync_client=True) as client:
        client.read_deployment_by_name(DEPLOYMENT)
    return True


def trigger(**parameters) -> tuple[str, str]:
    from prefect.deployments import run_deployment

    # run_deployment creates a flow run and polls until it finishes, which is
    # what a schedule or `prefect deployment run --watch` does.
    flow_run = run_deployment(
        DEPLOYMENT, parameters=parameters or None, poll_interval=1, timeout=180
    )
    print(
        f"Flow run {flow_run.name} ({flow_run.id}) finished {flow_run.state.name}",
        flush=True,
    )
    return str(flow_run.id), flow_run.state.name


def wait_until_finished(flow_run_id: str, timeout: float = 180) -> str:
    """Poll the flow run until it reaches a final state, like `prefect flow-run watch`."""
    from prefect.client.orchestration import get_client

    final: list[str] = []

    def finished() -> bool:
        with get_client(sync_client=True) as client:
            state = client.read_flow_run(flow_run_id).state
        if state and state.is_final():
            final.append(state.name)
            return True
        return False

    wait_for(finished, f"flow run {flow_run_id}", timeout)
    return final[0]


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGINT)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)


def print_timings(runs: list[tuple[str, str]]) -> None:
    import asyncio

    from history import attempt_summary, task_runs_for

    from prefect import get_client

    async def collect():
        async with get_client() as client:
            return [
                (label, await task_runs_for(client, fr_id)) for label, fr_id in runs
            ]

    print("\nWall-clock time per attempt:")
    for label, task_runs in asyncio.run(collect()):
        for attempt, seconds, executed, total in attempt_summary(task_runs):
            name = label if attempt == 1 else "retry of the first run"
            print(
                f"  {name:<34} {seconds:>5.1f}s  {executed} of {total} task runs executed"
            )


def check_counts() -> int:
    executed = {c.stem: int(c.read_text()) for c in sorted(STATE_DIR.glob("*.count"))}
    print("\nHow many times each step executed across all four runs:")
    for name, n in executed.items():
        print(f"  {name:<22} {n}")

    # Run 1 fails on enterprise, the retry reruns only enterprise and the steps
    # after it, run 3 reuses the features across runs, run 4 rebuilds them.
    expected = {
        "evaluate": 3,  # the retry, runs 3 and 4
        "features-enterprise": 2,  # run 1 and the forced rebuild in run 4
        "features-mid-market": 2,
        "features-self-serve": 2,
        "load_events": 5,  # 3 tries in run 1, cached in the retry, once in runs 3 and 4
        "publish": 3,
        "train-enterprise": 4,  # fails in run 1, then the retry, runs 3 and 4
        "train-mid-market": 3,  # runs 1, 3 and 4; cached in the retry
        "train-self-serve": 3,
    }
    if executed != expected:
        print(f"Unexpected execution counts. Expected {expected}")
        return 1
    return 0


def main(keep_server: bool) -> int:
    step("1. Start a Prefect server and serve the deployment")
    # Check before cleaning up: a server left up with --keep-server keeps its
    # database and results in PREFECT_HOME, and deleting them would wipe the
    # history it was left up to show.
    try:
        server_healthy()
    except OSError:
        pass  # nothing listening, as expected
    else:
        print(
            f"Something is already serving {API_URL}. Its run history is untouched."
            " Stop it, or set DEMO_PREFECT_PORT to run the demo on another port."
        )
        return 1
    for path in (PREFECT_HOME, STATE_DIR):
        shutil.rmtree(path, ignore_errors=True)
    STATE_DIR.mkdir()
    server = start(
        str(BIN / "prefect"),
        "server",
        "start",
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        log="server.log",
    )
    runner = None
    try:
        wait_for(server_healthy, "the Prefect server")
        print(f"Prefect server at {UI_URL}, UI at {UI_URL}/v2")
        run(sys.executable, "labels.py", "--all-but", "enterprise")
        runner = start(sys.executable, "pipeline.py", log="serve.log")
        wait_for(deployment_ready, f"the {DEPLOYMENT} deployment")
        print(f"Serving {DEPLOYMENT}")

        step("2. Run the deployment. Enterprise churn labels haven't landed yet.")
        failed_id, state = trigger()
        if state != "Failed":
            print("Expected the first run to fail.")
            return 1

        step("3. Inspect the failed run")
        run(sys.executable, "history.py", failed_id)

        step("4. The labels land. Retry the same flow run.")
        run(sys.executable, "labels.py", "enterprise")
        retry = run(str(BIN / "prefect"), "flow-run", "retry", failed_id)
        if retry.returncode != 0:
            return retry.returncode
        state = wait_until_finished(failed_id)
        print(
            f"The served deployment picked the retry up. Final state: {state}",
            flush=True,
        )
        if state != "Completed":
            return 1
        run(sys.executable, "history.py", failed_id)

        runs = [("first run, fails on enterprise", failed_id)]

        step("5. Tomorrow: new churn outcomes land and a new flow run starts")
        run(
            sys.executable,
            "labels.py",
            "--as-of",
            "2",
            "self-serve",
            "mid-market",
            "enterprise",
        )
        runs.append(("next day, features from cache", trigger()[0]))

        step("6. Day 3: force the features to rebuild with refresh_features=True")
        run(
            sys.executable,
            "labels.py",
            "--as-of",
            "3",
            "self-serve",
            "mid-market",
            "enterprise",
        )
        last_id, _ = trigger(refresh_features=True)
        runs.append(("day 3, features rebuilt", last_id))

        step("7. Run history, metrics history and what actually executed")
        run(sys.executable, "history.py", last_id)
        print_timings(runs)
        return check_counts()
    finally:
        if runner:
            stop(runner)
        if keep_server:
            print(
                f"\nServer still running. UI at {UI_URL}/v2. Stop it with: kill {server.pid}"
            )
        else:
            stop(server)


if __name__ == "__main__":
    sys.exit(main(keep_server="--keep-server" in sys.argv))
