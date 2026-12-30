"""Check both the app's decision and the actual index left by the Dagster job."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from trial_policy.markdown import clear_trial_length, compare_policies, read_policy
from trial_policy.policy import TRIAL, digest

SAMPLES = Path(__file__).resolve().parents[1] / "policies"


class PolicyFileTest(unittest.TestCase):
    def test_conflict_preserves_the_previous_index(self):
        previous = read_policy(SAMPLES / "indexed.md")
        current = read_policy(SAMPLES / "conflicting.md")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = compare_policies(root, previous, current)
            index = json.loads((root / "index.json").read_bytes())
        self.assertEqual(rows[-1], ("After refresh", 30, None, "Blocked"))
        self.assertEqual(index["page_sha256"][TRIAL], digest(previous.encode()))

    def test_mixed_units_cannot_replace_the_index(self):
        with TemporaryDirectory() as tmp:
            rows = compare_policies(
                Path(tmp), "Trial: 7 days", "Trial: 14 days\nTrial: 3 weeks"
            )
        self.assertEqual(rows[-1], ("After refresh", 7, None, "Blocked"))

    def test_invalid_old_copy_can_recover(self):
        with TemporaryDirectory() as tmp:
            rows = compare_policies(
                Path(tmp),
                "Refunds within 30 days.",
                read_policy(SAMPLES / "current.md"),
            )
        self.assertEqual(rows[0], ("Before refresh", None, None, "Old copy blocked"))
        self.assertEqual(rows[1], ("After refresh", 14, 14, "Passed"))

    def test_refuse_unrelated_or_uncertain_durations(self):
        for text in (
            "",
            "# Trial\n\nRefunds within 14 days.",
            "Trial: 0 days",
            "The trial lasts 7 or 14 days.",
            "Trial: 7 days\nTrial: 14 days",
            "Trial: 7 days\nRefunds within 30 days.",
            "Trial: 7 days\nFree trial: 2 weeks",
            "Trial: 7 days\nThe free trial lasts 48 hours.",
            "Trial: 7 days\nNo free trial is available.",
            "# No free trial\nTrial: 7 days",
            "Trial: 1.5 days",
            "Trial: 7 days unless you upgrade.",
            "~~~\nTrial: 7 days\n~~~",
            "<!--\nTrial: 5 days\n-->",
        ):
            with self.subTest(text=text):
                self.assertFalse(clear_trial_length(text))
        self.assertTrue(clear_trial_length("# Trial\n\nFREE TRIAL: 1 day"))
        self.assertTrue(clear_trial_length("Your trial period is 21 days."))

    def test_files_with_same_name_in_different_folders(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder, days in (("old", 30), ("new", 1)):
                (root / folder).mkdir()
                (root / folder / "trial.md").write_text(
                    f"Trial: {days} day" + ("s" if days > 1 else "")
                )
            rows = compare_policies(
                root,
                read_policy(root / "old/trial.md"),
                read_policy(root / "new/trial.md"),
            )
        self.assertEqual(
            rows,
            [
                ("Before refresh", 30, None, "Pending"),
                ("After refresh", 1, 1, "Passed"),
            ],
        )
