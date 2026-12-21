"""Exercise the keyless entrypoint with real Dagster runs and recorded replies."""

import json
import unittest
from unittest.mock import patch

from trial_policy.experiment import verify

from main import RESULTS, replay


class OfflineReplayTest(unittest.TestCase):
    def setUp(self):
        self.recording = json.loads(
            (RESULTS / "trace.json").read_text(encoding="utf-8")
        )

    @patch(
        "trial_policy.models.encoder", side_effect=AssertionError("download attempted")
    )
    @patch(
        "trial_policy.models.HTTPSConnection",
        side_effect=AssertionError("API call attempted"),
    )
    def test_replay_runs_the_pipeline_locally(self, _connection, _encoder):
        trace = replay(self.recording)
        self.assertEqual(verify(trace), [])
        self.assertNotEqual(
            trace["records"][0]["run_id"], self.recording["records"][0]["run_id"]
        )

    def test_replay_rejects_an_unrelated_prompt(self):
        self.recording["records"][0]["messages"][1]["content"] = "Unrelated question"
        with self.assertRaisesRegex(ValueError, "recorded conversation"):
            replay(self.recording)
