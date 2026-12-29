"""Exercise the terminal example without credentials, model downloads or a browser."""

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from trial_policy.experiment import run, verify

from main import main


class TerminalTest(unittest.TestCase):
    def run_cli(self, *args):
        output = io.StringIO()
        with patch("sys.argv", ["main.py", *args]), redirect_stdout(output):
            main()
        return output.getvalue()

    def test_default_does_not_need_the_recording_or_a_model(self):
        read_text = Path.read_text

        def read_file(path, *args, **kwargs):
            self.assertNotEqual(path.name, "trace.json")
            return read_text(path, *args, **kwargs)

        with (
            patch.object(Path, "read_text", read_file),
            patch(
                "trial_policy.models.embed",
                side_effect=AssertionError("model download"),
            ),
            patch(
                "trial_policy.models.HTTPSConnection",
                side_effect=AssertionError("API call"),
            ),
        ):
            output = self.run_cli()
        self.assertIn("30 days [trial.md@v1]", output)
        self.assertIn("Ask support", output)
        self.assertIn("14 days [trial.md@v2]", output)

    def test_changed_policy_drives_the_answer(self):
        with TemporaryDirectory() as work:
            trace = run(Path(work), trial_days=7)
        self.assertEqual(verify(trace, trial_days=7), [])
        self.assertIsNone(trace["model"])
        self.assertFalse(any(row["model_called"] for row in trace["records"]))
        self.assertEqual(trace["records"][2]["answer"], "30 days [trial.md@v1]")
        self.assertEqual(trace["records"][-1]["answer"], "7 days [trial.md@v2]")

    def test_compare_guards_prints_both_results_without_a_model(self):
        with (
            patch("trial_policy.models.embed", side_effect=AssertionError("download")),
            patch(
                "trial_policy.models.HTTPSConnection", side_effect=AssertionError("API")
            ),
        ):
            output = self.run_cli("--compare-guards")
        edited = [
            " ".join(line.split())
            for line in output.splitlines()
            if line.startswith("Refunds edited")
        ]
        self.assertEqual(
            edited,
            [
                "Refunds edited Trial length Ask support 14 days",
                "Refunds edited Refund window Ask support Ask support",
            ],
        )

    def test_replay_is_explicit_and_preserves_the_original_answers(self):
        with patch("main.run", side_effect=AssertionError("new pipeline run")):
            output = self.run_cli("--replay")
        self.assertIn("Recorded Claude answers", output)
        self.assertIn("30 days. [trial.md@v1]", output)
        self.assertIn("14 days [trial.md@v2]", output)
