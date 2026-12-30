# ---
# title: Recover a remote inventory calculation after a lost response
# description: Retry a submission with one stable key, then use Prefect task retries to check the original Primitive run.
# owner: "@h-gunasekara"
# targets:
#   prefect: ">=3.9.8"
# dependencies: ["httpx>=0.28,<1"]
# tags: [retries, idempotency, background-jobs]
# timeout: 120
# ---
"""Run with Python 3.12+ from the repository root.

    uv run --isolated --no-project --with 'prefect>=3.9.8' --with 'httpx>=0.28,<1' python prefect/integrations/primitive/recover_inventory_run.py

The default simulates the job service in memory. On a clean machine Prefect
starts its own temporary local server. Watch Prefect retry a lost
reply, then a pending read. Two POSTs resolve to one run. The second GET returns
49,415 stockouts across 100,000 simulated months. No service key is needed.

Optional hosted exercise (uses credit). Deploy the inventory job in a
development project using the steps at
https://github.com/primitivesystemsdev/examples/tree/main/python#connect-a-development-project
Check your credit budget and keep the active version fixed. A deployment between
the preflight and acceptance can spend credit on a different version.
Set PRIMITIVE_PROJECT_ID and PRIMITIVE_VERSION_ID to the reviewed IDs. Inject
PRIMITIVE_API_KEY (read and run only) into the worker environment, never a
flow parameter. Append --submit to authorize one fixed synthetic revision,
including one same-key retry on a read timeout. Save the printed receipt.
Append --resume RUN_ID instead to check the original run without submitting.

The hosted path makes up to four status checks five seconds apart. Stopping the
checks leaves the worker running. If you never got a receipt, check Runs
before taking further action. Use a separate stored key per immutable input
revision when adapting this single-revision exercise.
"""

import argparse
import json
import os
import re

import httpx

from prefect import flow, get_run_logger, task

# A logical revision survives a restart. A task run ID or random value generated
# inside a retry would give the service a different request to process.
KEY = "prefect/inventory/stock-300-v1"
INPUT = {"seed": 41, "stock": 300, "trials": 100000}
EXPECTED = {"trials": 100000, "stockouts": 49415, "totalShortfall": 1319085}


class Pending(Exception):
    """The worker is still busy. Only the read should run again."""


def retry_timeout(task, task_run, state):
    return isinstance(state.result(raise_on_failure=False), httpx.ReadTimeout)


def retry_read(task, task_run, state):
    return isinstance(state.result(raise_on_failure=False), Pending | httpx.ReadTimeout)


class JobFixture:
    """Record acceptance before dropping the first reply."""

    version = "ver_" + "1" * 32
    receipt = "run_" + "2" * 32

    def __init__(self):
        self.posts = []
        self.reads = 0

    def __call__(self, request: httpx.Request):
        run = {"id": self.receipt, "job": "inventory", "versionId": self.version}
        if request.method == "POST":
            if request.url.path != "/v1/jobs/inventory/runs":
                raise ValueError("Expected an inventory submission")
            self.posts.append(
                (request.headers["Idempotency-Key"], json.loads(request.content))
            )
            if len(self.posts) == 1:
                raise httpx.ReadTimeout("Accepted, but the reply was lost")
            if self.posts != [(KEY, {"input": INPUT})] * 2:
                raise ValueError("Expected two identical inventory requests")
            return httpx.Response(202, json={**run, "status": "queued"})

        if request.method != "GET" or request.url.path != f"/v1/runs/{self.receipt}":
            raise ValueError("Expected a read of the saved run")
        self.reads += 1
        if self.reads == 1:
            return httpx.Response(200, json={**run, "status": "running"})
        return httpx.Response(
            200, json={**run, "status": "succeeded", "output": EXPECTED}
        )


def checked(response, expected=200):
    if response.status_code != expected:
        raise RuntimeError(
            f"Unexpected HTTP {response.status_code}. Check the original run."
        )
    return response.json()


@flow(persist_result=False)
def inventory(submit: bool = False, resume: str | None = None):
    if resume is not None and (submit or not re.fullmatch(r"run_[a-f0-9]{32}", resume)):
        raise ValueError("Resume with one saved inventory run ID")
    demo = None if submit or resume else JobFixture()
    version = demo.version if demo else os.environ["PRIMITIVE_VERSION_ID"]
    if not re.fullmatch(r"ver_[a-f0-9]{32}", version):
        raise ValueError("Check the reviewed job version")

    def client():
        if demo:
            return httpx.Client(
                base_url="https://jobs.invalid/v1/", transport=httpx.MockTransport(demo)
            )
        key = os.environ["PRIMITIVE_API_KEY"]
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{16,256}", key):
            raise ValueError("Check the server key")
        return httpx.Client(
            base_url="https://primitivesystems.dev/v1/",
            headers={"Authorization": "Bearer " + key},
            timeout=8,
            follow_redirects=False,
            trust_env=False,
        )

    def check_project(api):
        if demo:
            return
        me = checked(api.get("me"))
        if (
            me["projectId"] != os.environ["PRIMITIVE_PROJECT_ID"]
            or me["environment"] != "development"
            or sorted(me["scopes"]) != ["read", "run"]
        ):
            raise ValueError("Check the development project and key scopes")

    def check_receipt(run):
        if (
            run["job"] != "inventory"
            or run["versionId"] != version
            or not re.fullmatch(r"run_[a-f0-9]{32}", run["id"])
        ):
            raise ValueError("Unexpected inventory receipt")

    # Keep the client local to each attempt. No credentials enter task inputs.
    @task(
        retries=1,
        retry_delay_seconds=1,
        retry_condition_fn=retry_timeout,
        persist_result=False,
    )
    def submit_once():
        with client() as api:
            check_project(api)
            if not demo:
                jobs = checked(api.get("jobs"))["items"]
                active = [
                    j["activeVersionId"] for j in jobs if j["name"] == "inventory"
                ]
                if active != [version]:
                    raise ValueError("Check the active inventory version")
            receipt = checked(
                api.post(
                    "jobs/inventory/runs",
                    headers={"Idempotency-Key": KEY},
                    json={"input": INPUT},
                ),
                202,
            )
        check_receipt(receipt)
        return receipt["id"]

    # Only a pending state or a read timeout merits another GET. Stop on a
    # failed job, a changed receipt, an HTTP error or an unexpected answer.
    @task(
        retries=3,
        retry_delay_seconds=1 if demo else 5,
        retry_condition_fn=retry_read,
        persist_result=False,
    )
    def read_result(run_id):
        with client() as api:
            check_project(api)
            run = checked(api.get(f"runs/{run_id}"))
        check_receipt(run)
        if run["id"] != run_id:
            raise ValueError("Run ID changed")
        if run["status"] in {
            "queued",
            "starting",
            "running",
            "retry_wait",
            "cancel_requested",
        }:
            raise Pending("Check this receipt again")
        if run["status"] != "succeeded" or run.get("output") != EXPECTED:
            raise ValueError("Check the job status and synthetic result")
        return run["output"]

    receipt = resume or submit_once()
    if demo:
        get_run_logger().info("Simulated receipt %s", receipt)
    else:
        print(f"Save this receipt for --resume {receipt}", flush=True)
    result = read_result(receipt)
    if demo and (len(demo.posts) != 2 or demo.reads != 2):
        raise ValueError("Expected two submissions and two reads in the demo")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--submit", action="store_true", help="Authorize the hosted calculation"
    )
    mode.add_argument("--resume", metavar="RUN_ID", help="Read a saved hosted receipt")
    args = parser.parse_args()
    print(inventory(submit=args.submit, resume=args.resume))
