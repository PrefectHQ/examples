"""The factory response is simulated. Optional storage tests use real local Azurite."""

import json
import os
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import requests
from azure.core.credentials import AccessToken
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.core.pipeline.transport import RequestsTransport, RequestsTransportResponse
from azure.mgmt.datafactory import DataFactoryManagementClient
from azure.storage.blob import BlobServiceClient
from revenue.components import adf_delivery
from revenue.definitions import defs
from revenue.report import read_delivery

import dagster as dg

PIPELINE = "copy_revenue"
ENV = {
    "ADF_RESOURCE_GROUP": "local-test",
    "ADF_FACTORY": "my-test-factory",
    "ADF_PIPELINE": PIPELINE,
    "AZURE_SUBSCRIPTION_ID": str(uuid4()),
}


def factory_run(run_id, status="Succeeded", pipeline=PIPELINE):
    return {"pipelineName": pipeline, "runId": run_id, "status": status}


def simulate_sensor(*pages):
    """Exercise the actual Azure SDK request and parser with canned HTTP responses."""
    payloads = []
    responses = iter(pages)

    def respond(request, **kwargs):
        if (
            not request.url.split("?")[0]
            .lower()
            .endswith("/factories/my-test-factory/querypipelineruns")
        ):
            raise AssertionError(request.url)
        payloads.append(json.loads(request.body))
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(next(responses)).encode()
        return RequestsTransportResponse(request, response)

    credential = Mock(spec=["get_token"])
    credential.get_token.return_value = AccessToken(
        "local-placeholder", int(time.time()) + 3600
    )
    transport = RequestsTransport()
    transport.send = respond
    client = DataFactoryManagementClient(
        credential, ENV["AZURE_SUBSCRIPTION_ID"], transport=transport
    )
    with (
        patch.dict(os.environ, ENV),
        patch.object(adf_delivery, "DataFactoryManagementClient", return_value=client),
        dg.build_sensor_context() as context,
    ):
        tick = defs().resolve_sensor_def("watch_adf").evaluate_tick(context)
        assert datetime.fromisoformat(tick.cursor) <= datetime.now(UTC)
    return tick.run_requests, payloads


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.job = defs().resolve_job_def("report_job")

    def check_report(self, run_config, passed, missing, extra="None"):
        result = self.job.execute_in_process(
            run_config=run_config, raise_on_error=False
        )
        self.assertEqual(result.success, passed)
        (check,) = result.get_asset_check_evaluations()
        self.assertEqual(check.passed, passed)
        self.assertEqual(check.metadata["missing"].value, missing)
        self.assertEqual(check.metadata["extra or repeated"].value, extra)
        self.assertEqual(check.metadata["subtotal"].value, "$200.00")
        keys = [event.asset_key for event in result.get_asset_materialization_events()]
        self.assertIn(dg.AssetKey("daily_revenue"), keys)
        self.assertEqual(dg.AssetKey("published_report") in keys, passed)
        if passed:
            self.assertEqual(result.output_for_node("published_report"), "$200.00")

    def test_missing_zero_and_recovery(self):
        for delivery in ("complete", "missing-provider", "restored"):
            missing = delivery == "missing-provider"
            with self.subTest(delivery=delivery):
                self.check_report(
                    adf_delivery.run_config(delivery),
                    not missing,
                    "Google Play" if missing else "None",
                )

    def test_four_rows_and_right_total_can_still_fail(self):
        csv = Path("fixtures/missing-provider.csv").read_text() + "Clearhaus,0\n"
        with patch("revenue.report.read_delivery", return_value=("duplicate.csv", csv)):
            self.check_report(
                adf_delivery.run_config("complete"), False, "Google Play", "Clearhaus"
            )

    def test_failed_or_unfinished_runs_request_nothing(self):
        runs = [
            factory_run(str(uuid4()), state)
            for state in ("Failed", "InProgress", "Queued", "Cancelled")
        ]
        requests_, _ = simulate_sensor({"value": runs})
        self.assertEqual(requests_, [])

    def test_filter_pagination_and_stable_run_key(self):
        run_id = str(uuid4())
        runs, bodies = simulate_sensor(
            {
                "value": [factory_run(str(uuid4()), pipeline="another")],
                "continuationToken": "page2",
            },
            {"value": [factory_run(run_id)]},
        )
        self.assertEqual(
            bodies[0]["filters"],
            [{"operand": "PipelineName", "operator": "Equals", "values": [PIPELINE]}],
        )
        self.assertEqual(bodies[1]["continuationToken"], "page2")
        again, _ = simulate_sensor({"value": [factory_run(run_id)]})
        self.assertEqual([r.run_key for r in runs], [run_id])
        self.assertEqual(again[0].run_key, run_id)
        self.assertEqual(runs[0].tags["adf_run_id"], run_id)
        self.assertEqual(runs[0].run_config, adf_delivery.run_config(run_id))

    def test_invalid_id_never_reads_arbitrary_files(self):
        with self.assertRaises(ValueError):
            read_delivery("../complete")

    @unittest.skipUnless(
        os.getenv("AZURITE_TEST_KEY"), "Start the local Azurite emulator first"
    )
    def test_azurite_reads_only_the_blob_from_each_successful_run(self):
        with BlobServiceClient(
            "http://127.0.0.1:10792/revenue", credential=os.environ["AZURITE_TEST_KEY"]
        ) as service:
            try:
                service.create_container("landing")
            except ResourceExistsError:
                pass
            good, bad, absent = (str(uuid4()) for _ in range(3))
            for run_id, fixture in ((good, "complete"), (bad, "missing-provider")):
                blob = service.get_blob_client("landing", f"runs/{run_id}/revenue.csv")
                blob.upload_blob(Path(f"fixtures/{fixture}.csv").read_bytes())
            requests_, _ = simulate_sensor(
                {
                    "value": [
                        factory_run(absent, "Failed"),
                        factory_run(bad),
                        factory_run(good),
                    ]
                }
            )
            self.assertEqual([r.run_key for r in requests_], [bad, good])
            self.check_report(requests_[0].run_config, False, "Google Play")
            self.check_report(requests_[1].run_config, True, "None")
            with self.assertRaises(ResourceNotFoundError):
                read_delivery(absent)
