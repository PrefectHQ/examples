"""Retry a failed report after another delivery for the same day has succeeded."""

import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from demo import job
from revenue.adf_delivery import run_config
from revenue.report import EXPECTED

import dagster as dg


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.report_job = dg.reconstructable(job)
        self.instance = self.enterContext(
            dg.DagsterInstance.local_temp(overrides={"telemetry": {"enabled": False}})
        )

    def launch(self, delivery=None, retry=None):
        # Each run gets new resources. Keep the steps in this process for fault injection.
        return dg.execute_job(
            self.report_job,
            instance=self.instance,
            run_config={
                **(run_config(delivery).to_config_dict() if delivery else {}),
                "execution": {"config": {"in_process": {}}},
            },
            tags={"dagster/partition": "2026-01-05"},
            asset_selection=None
            if delivery or retry
            else [dg.AssetKey("published_report")],
            reexecution_options=retry,
        )

    def test_retry_uses_the_original_delivery(self):
        # The fixtures normally have identical totals. Give the first copy one more dollar.
        original = Path("fixtures/complete.csv").read_text().replace("12000", "12100")
        with (
            patch(
                "revenue.report.read_delivery", return_value=("complete.csv", original)
            ),
            # Pass the check and fail the report step.
            patch(
                "revenue.report.provider_counts",
                side_effect=[Counter(EXPECTED), dg.Failure("Transient failure")],
            ),
        ):
            first = self.launch("complete")
        self.assertEqual(
            [e.step_key for e in first.get_step_failure_events()], ["published_report"]
        )

        second = self.launch("restored")
        self.assertTrue(second.success)
        (report,) = second.asset_materializations_for_node("published_report")
        self.assertEqual(report.metadata["revenue"].value, "$200.00")

        retry = self.launch(
            "complete", dg.ReexecutionOptions.from_failure(first.run_id, self.instance)
        )
        self.assertTrue(retry.success)
        (event,) = retry.get_asset_materialization_events()
        self.assertEqual(event.asset_key, dg.AssetKey("published_report"))
        (report,) = retry.asset_materializations_for_node("published_report")
        self.assertEqual(report.metadata["revenue"].value, "$201.00")

    def test_retry_of_a_standalone_report_keeps_its_original_input(self):
        self.assertFalse(self.launch("missing-provider").success)
        blocked = self.launch()
        self.assertFalse(blocked.success)
        self.assertTrue(self.launch("restored").success)

        retry = self.launch(
            retry=dg.ReexecutionOptions.from_failure(blocked.run_id, self.instance)
        )
        self.assertFalse(retry.success)
        (failed,) = retry.get_step_failure_events()
        self.assertIn("exactly once", str(failed.event_specific_data.error))
        self.assertTrue(self.launch().success)
