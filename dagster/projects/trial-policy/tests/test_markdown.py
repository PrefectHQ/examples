"""Exercise the Markdown command against the in-process Dagster pipeline."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from main import main


class MarkdownTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.indexed = Path(work.name) / "previous copy.md"
        self.current = Path(work.name) / "current.md"
        self.indexed.write_text("# Private trial\n\nThe free trial lasts 21 days.\n")
        self.args = ["--compare-policies", str(self.indexed), str(self.current)]

    def compare(self, text):
        self.current.write_text(text, encoding="utf-8")
        files = {p: p.read_bytes() for p in (self.indexed, self.current)}
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("sys.argv", ["main.py", *self.args]),
            patch(
                "trial_policy.models.encoder", side_effect=AssertionError("download")
            ),
            patch(
                "trial_policy.models.HTTPSConnection", side_effect=AssertionError("API")
            ),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            main()
        self.assertEqual(files, {p: p.read_bytes() for p in files})
        self.assertNotIn("Private trial", out.getvalue() + err.getvalue())
        return out.getvalue()

    def test_stale_until_published(self):
        output = self.compare("# Private trial\n\nThe free trial lasts 9 days.\n")
        self.assertRegex(output, r"Before refresh.*21 days.*Ask support")
        self.assertRegex(output, r"After refresh.*9 days")
        self.assertNotIn("Blocked", output)

    def test_edit_with_same_length_still_requires_a_refresh(self):
        output = self.compare("# Updated trial\n\nThe free trial lasts 21 days.\n")
        self.assertRegex(output, r"Before refresh.*21 days.*Ask support")
        self.assertRegex(output, r"After refresh.*21 days")

    def test_identical_files_are_current(self):
        output = self.compare(self.indexed.read_text())
        self.assertIn("Unchanged", output)
        self.assertIn("21 days", output)
        self.assertNotIn("Ask support", output)

    def test_conflicting_durations_block_publication(self):
        output = self.compare(
            "# Private trial\n\nThe free trial lasts 9 days.\n"
            "The free trial lasts 12 days.\n"
        )
        self.assertIn("Blocked", output)
        self.assertRegex(output, r"After refresh.*21 days.*Ask support")

    def assert_cli_error(self, args):
        err = io.StringIO()
        with (
            patch("sys.argv", ["main.py", *args]),
            redirect_stderr(err),
            self.assertRaises(SystemExit) as exc,
        ):
            main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("error:", err.getvalue())
        return err.getvalue()

    def test_missing_and_non_utf8_files(self):
        self.assertIn(self.current.name, self.assert_cli_error(self.args))
        self.current.write_bytes(b"\xff")
        self.assertIn("UTF-8", self.assert_cli_error(self.args))

    def test_requires_two_paths_and_cannot_combine_modes(self):
        self.current.write_bytes(self.indexed.read_bytes())
        for args in (
            self.args[:-1],
            self.args + ["--days", "7"],
            self.args + ["--replay"],
        ):
            with self.subTest(args=args):
                self.assert_cli_error(args)
