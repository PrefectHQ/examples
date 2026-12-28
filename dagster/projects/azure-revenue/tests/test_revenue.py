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
from demo import local_definitions
from revenue import adf_delivery
from revenue.definitions import build_definitions
from revenue.report import read_delivery

import dagster as dg

PIPELINE = "copy_revenue"
DAY = "2026-01-05"


def factory_run(run_id, status="Succeeded", pipeline=PIPELINE, day=DAY):
    return {
        "pipelineName": pipeline,
        "runId": run_id,
        "status": status,
        "parameters": {"businessDate": day},
    }


def emulator_storage():
    return AzureBlobStorageResource(
        account_url="http://127.0.0.1:10792/revenue",
        credential=AzureBlobStorageKeyCredential(key=os.environ["AZURITE_TEST_KEY"]),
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

    class TestFactory(adf_delivery.DataFactory):
        def client(self):
            return DataFactoryManagementClient(
                credential, self.subscription_id, transport=transport
            )

    adf = TestFactory(
        subscription_id=str(uuid4()),
        resource_group="local-test",
        factory="my-test-factory",
        pipeline=PIPELINE,
    )
    definitions = local_definitions()
    with dg.build_sensor_context(
        repository_def=definitions.get_repository_def(), resources={"adf": adf}
    ) as context:
        tick = definitions.resolve_sensor_def("watch_adf").evaluate_tick(context)
        assert datetime.fromisoformat(tick.cursor) <= datetime.now(UTC)
    return tick, payloads


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.job = local_definitions().resolve_job_def("report_job")

    def check_report(self, run_config, passed, missing, extra="None", job=None):
        result = (job or self.job).execute_in_process(
            run_config=run_config, partition_key=DAY, raise_on_error=False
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
        return result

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
        self.assertEqual(runs[0].partition_key, DAY)
        self.assertEqual(runs[0].tags["dagster/partition"], DAY)
        self.assertEqual(
            runs[0].run_config, adf_delivery.run_config(run_id).to_config_dict()
        )

    def test_only_copies_with_a_valid_business_date_launch(self):
        missing = factory_run(str(uuid4()))
        del missing["parameters"]
        runs = [missing] + [
            factory_run(str(uuid4()), day=day)
            for day in (
                "2026-02-30",
                "2025-12-31",
                "2100-01-01",
                DAY,
                "2026-01-06",
                DAY,
            )
        ]
        tick, _ = simulate_sensor({"value": runs})
        self.assertEqual(
            [r.partition_key for r in tick.run_requests], [DAY, "2026-01-06", DAY]
        )
        self.assertEqual(
            [r.run_key for r in tick.run_requests], [r["runId"] for r in runs[-3:]]
        )

    def test_report_job_excludes_unrelated_assets(self):
        @dg.asset
        def unrelated():
            raise AssertionError("report_job should only run the two revenue assets")

        merged = dg.Definitions.merge(
            local_definitions(), dg.Definitions(assets=[unrelated])
        )
        self.check_report(
            adf_delivery.run_config("complete"),
            True,
            "None",
            job=merged.resolve_job_def("report_job"),
        )

    def test_standalone_check_and_report_follow_the_selected_day(self):
        job = local_definitions().resolve_job_def("__ASSET_JOB")
        daily = dg.AssetKey("daily_revenue")
        report = dg.AssetKey("published_report")
        check = dg.AssetCheckKey(daily, "all_providers_reported")
        with dg.DagsterInstance.ephemeral() as instance:

            def launch(assets, checks, key=None, day=DAY):
                selected = job.get_subset(
                    asset_selection=set(assets),
                    asset_check_selection=set(checks),
                )
                return selected.execute_in_process(
                    instance=instance,
                    partition_key=day,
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
            # A different day's success cannot unblock this day's report.
            self.assertTrue(
                launch([daily, report], [check], "complete", "2026-01-06").success
            )
            self.assertFalse(launch([report], []).success)
            self.assertFalse(launch([report], [], day="2026-01-07").success)
            self.assertTrue(launch([daily, report], [check], "restored").success)
            self.assertTrue(launch([report], []).success)
            self.assertTrue(launch([daily], [check]).success)
            with patch(
                "revenue.report.read_delivery",
                return_value=("changed.csv", "provider,cents"),
            ):
                self.assertTrue(launch([report], []).success)
                changed = launch([daily], [check])
                self.assertIn(
                    "file has changed",
                    changed.failure_data_for_node("daily_revenue").error.message,
                )
                self.assertFalse(changed.get_asset_materialization_events())

    def test_invalid_id_never_reads_arbitrary_files(self):
        with self.assertRaises(ValueError):
            read_delivery("../complete", local_definitions().resources["blobs"])

    @unittest.skipUnless(
        os.getenv("AZURITE_TEST_KEY"), "Start the local Azurite emulator first"
    )
    def test_azurite_reads_only_the_blob_from_each_successful_run(self):
        with BlobServiceClient(
            "http://127.0.0.1:10792/revenue", credential=os.environ["AZURITE_TEST_KEY"]
        ) as service:
            for container in ("landing", "report-rows"):
                try:
                    service.create_container(container)
                except ResourceExistsError:
                    pass
            job = build_definitions(emulator_storage()).resolve_job_def("report_job")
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
                job=job,
            )
            result = self.check_report(
                requests_[1].run_config,
                True,
                "None",
                job=job,
            )
            stored = service.get_blob_client(
                "report-rows", f"{DAY}/{result.run_id}.json"
            )
            rows = json.loads(stored.download_blob().readall())
            self.assertEqual(rows, result.output_for_node("daily_revenue"))
            with self.assertRaises(ResourceNotFoundError):
                read_delivery(absent, emulator_storage())
