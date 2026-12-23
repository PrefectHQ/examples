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
from dagster_azure.blob import AzureBlobStorageKeyCredential, AzureBlobStorageResource
from revenue.components import adf_delivery
from revenue.definitions import defs
from revenue.report import DeliveryRows, read_delivery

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


def emulator_rows():
    return DeliveryRows(
        AzureBlobStorageResource(
            account_url="http://127.0.0.1:10792/revenue",
            credential=AzureBlobStorageKeyCredential(
                key=os.environ["AZURITE_TEST_KEY"]
            ),
        )
    )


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
    return tick, payloads


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.job = defs().resolve_job_def("report_job")

    def check_report(self, run_config, passed, missing, extra="None", resources=None):
        result = self.job.execute_in_process(
            run_config=run_config, resources=resources, raise_on_error=False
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
        tick, _ = simulate_sensor({"value": runs})
        self.assertEqual(tick.run_requests, [])
        self.assertIn(PIPELINE, tick.skip_message)
        self.assertIn(" from ", tick.skip_message)
        self.assertIn(" to ", tick.skip_message)

    def test_filter_pagination_and_stable_run_key(self):
        run_id = str(uuid4())
        tick, bodies = simulate_sensor(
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
        runs = tick.run_requests
        again, _ = simulate_sensor({"value": [factory_run(run_id)]})
        self.assertEqual([r.run_key for r in runs], [run_id])
        self.assertEqual(again.run_requests[0].run_key, run_id)
        self.assertEqual(runs[0].tags["adf_run_id"], run_id)
        self.assertEqual(runs[0].run_config, adf_delivery.run_config(run_id))

    def test_standalone_check_and_report_follow_the_last_delivery(self):
        job = defs().resolve_job_def("__ASSET_JOB")
        daily = dg.AssetKey("daily_revenue")
        report = dg.AssetKey("published_report")
        check = dg.AssetCheckKey(daily, "all_providers_reported")
        with dg.DagsterInstance.ephemeral() as instance:

            def launch(assets, checks, key=None):
                selected = job.get_subset(
                    asset_selection=set(assets),
                    asset_check_selection=set(checks),
                )
                return selected.execute_in_process(
                    instance=instance,
                    run_config=adf_delivery.run_config(key) if key else {},
                    raise_on_error=False,
                )

            self.assertTrue(launch([daily, report], [check], "complete").success)
            self.assertTrue(launch([], [check]).get_asset_check_evaluations()[0].passed)
            failed = launch([daily, report], [check], "missing-provider")
            self.assertFalse(failed.success)
            self.assertFalse(failed.get_asset_check_evaluations()[0].passed)
            self.assertFalse(
                launch([], [check]).get_asset_check_evaluations()[0].passed
            )
            rejected = launch([report], [])
            self.assertFalse(rejected.success)
            self.assertIn(
                "exactly once",
                rejected.failure_data_for_node("published_report").error.message,
            )
            self.assertFalse(rejected.get_asset_materialization_events())
            self.assertTrue(launch([daily, report], [check], "restored").success)
            self.assertTrue(launch([report], []).success)
            self.assertTrue(launch([daily], [check]).success)
            with patch(
                "revenue.report.read_delivery",
                return_value=("changed.csv", "provider,cents"),
            ):
                changed = launch([report], [])
                self.assertIn(
                    "file has changed",
                    changed.failure_data_for_node("published_report").error.message,
                )
                self.assertFalse(changed.get_asset_materialization_events())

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
            tick, _ = simulate_sensor(
                {
                    "value": [
                        factory_run(absent, "Failed"),
                        factory_run(bad),
                        factory_run(good),
                    ]
                }
            )
            requests_ = tick.run_requests
            self.assertEqual([r.run_key for r in requests_], [bad, good])
            self.check_report(
                requests_[0].run_config,
                False,
                "Google Play",
                resources={"delivery_rows": emulator_rows()},
            )
            self.check_report(
                requests_[1].run_config,
                True,
                "None",
                resources={"delivery_rows": emulator_rows()},
            )
            with self.assertRaises(ResourceNotFoundError):
                read_delivery(absent, emulator_rows().storage)
