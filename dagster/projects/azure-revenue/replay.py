"""Replay simulated ADF responses against local Azurite. Never contacts Azure."""

import argparse
import os
from pathlib import Path
from uuid import uuid4

from azure.core.exceptions import ResourceExistsError
from azure.storage.blob import BlobServiceClient
from demo import job
from tests.test_revenue import emulator_rows, factory_run, simulate_sensor

import dagster as dg


def main():
    examples = ("complete", "absent", "missing-provider", "restored")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only", choices=examples, help="Replay one case to inspect in the UI"
    )
    args = parser.parse_args()
    report_job = job()
    with (
        dg.DagsterInstance.get() as instance,
        BlobServiceClient(
            "http://127.0.0.1:10792/revenue", credential=os.environ["AZURITE_TEST_KEY"]
        ) as service,
    ):
        try:
            service.create_container("landing")
        except ResourceExistsError:
            pass
        for example in [args.only] if args.only else examples:
            run_id = str(uuid4())
            file = Path(f"fixtures/{example}.csv")
            if file.exists():
                service.get_blob_client(
                    "landing", f"runs/{run_id}/revenue.csv"
                ).upload_blob(file.read_bytes())
            status = "Succeeded" if file.exists() else "Failed"
            tick, _ = simulate_sensor({"value": [factory_run(run_id, status)]})
            if not tick.run_requests:
                if example != "absent":
                    raise RuntimeError("Expected a run request")
                print(f"{example}: simulated {status} -> no Dagster run")
                continue
            (request,) = tick.run_requests
            result = report_job.execute_in_process(
                instance=instance,
                run_config=request.run_config,
                resources={"delivery_rows": emulator_rows()},
                tags={**request.tags, "delivery": example, "source": "local-azurite"},
                raise_on_error=False,
            )
            (check,) = result.get_asset_check_evaluations()
            if (
                result.success != (example != "missing-provider")
                or check.passed != result.success
            ):
                raise RuntimeError(f"Unexpected result for {example}")
            print(
                f"{example}: simulated {status} {run_id} -> Dagster {result.run_id} "
                f"subtotal {check.metadata['subtotal'].value}, missing {check.metadata['missing'].value}"
            )


if __name__ == "__main__":
    main()
