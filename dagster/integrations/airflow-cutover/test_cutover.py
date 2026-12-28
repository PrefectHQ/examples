"""Exercise the checker with local, reproducible Airflow run metadata."""

import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO

from cutover import as_utc, compare, daily_partition, main

import dagster as dg


class CutoverTests(unittest.TestCase):
    def run_check(self, start, end, key, zone="UTC", *, preview=False):
        output = StringIO()
        args = [
            "--airflow-start",
            start,
            "--airflow-end",
            end,
            "--dagster-key",
            key,
            "--dagster-zone",
            zone,
        ]
        if preview:
            args.append("--preview-backfill")
        with redirect_stdout(output):
            code = main(args)
        return code, output.getvalue()

    def test_same_instant_in_different_zones(self):
        code, text = self.run_check(
            "2026-03-08T00:00:00-05:00",
            "2026-03-09T04:00:00Z",
            "2026-03-09",
            "America/New_York",
        )
        self.assertEqual(code, 0)
        self.assertIn("23:00:00 elapsed, UTC offset changed", text)
        self.assertIn("Continuous coverage at 2026-03-09T04:00:00+00:00", text)

    def test_missing_day(self):
        code, text = self.run_check(
            "2026-01-01T00:00Z", "2026-01-02T00:00Z", "2026-01-03"
        )
        self.assertEqual(code, 1)
        self.assertIn("Gap of 1 day, 0:00:00 from 2026-01-02T00:00:00+00:00", text)
        self.assertNotIn("Backfill", text)

    def test_preview_separates_the_missing_hour_from_full_days(self):
        code, text = self.run_check(
            "2026-11-01T04:00Z",
            "2026-11-02T04:00Z",
            "2026-11-04",
            "America/New_York",
            preview=True,
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            text.splitlines()[3:],
            [
                "Backfill preview (America/New_York, read-only)",
                "2026-11-01  Manual review (missing 2026-11-01T23:00:00-05:00 to 2026-11-02T00:00:00-05:00)",
                "2026-11-02  Backfill candidate (full day missing)",
                "2026-11-03  Backfill candidate (full day missing)",
            ],
        )

    def test_preview_counts_short_and_long_days_as_full_partitions(self):
        for start, end, missing, first in [
            ("2026-03-07T05:00Z", "2026-03-08T05:00Z", "2026-03-08", "2026-03-09"),
            ("2026-10-31T04:00Z", "2026-11-01T04:00Z", "2026-11-01", "2026-11-02"),
        ]:
            with self.subTest(missing=missing):
                code, text = self.run_check(
                    start, end, first, "America/New_York", preview=True
                )
                self.assertEqual(code, 1)
                self.assertEqual(
                    text.splitlines()[4:],
                    [f"{missing}  Backfill candidate (full day missing)"],
                )

    def test_preview_partial_day_uses_local_key_and_never_suggests_a_full_rerun(self):
        code, text = self.run_check(
            "2026-01-01T18:30Z",
            "2026-01-02T18:45Z",
            "2026-01-04",
            "Asia/Kolkata",
            preview=True,
        )
        self.assertEqual(code, 1)
        self.assertIn(
            "2026-01-03  Manual review (missing 2026-01-03T00:15:00+05:30", text
        )
        self.assertNotIn("Backfill candidate", text)

    def test_preview_skips_a_date_that_did_not_exist(self):
        code, text = self.run_check(
            "2011-12-28T10:00Z",
            "2011-12-29T10:00Z",
            "2012-01-01",
            "Pacific/Apia",
            preview=True,
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            [
                line.split()[0]
                for line in text.splitlines()
                if "Backfill candidate" in line
            ],
            ["2011-12-29", "2011-12-31"],
        )

    def test_preview_has_no_candidates_for_continuity_or_overlap(self):
        for first, expected in [("2026-01-02", 0), ("2026-01-01", 1)]:
            with self.subTest(first=first):
                code, text = self.run_check(
                    "2026-01-01T00:00Z", "2026-01-02T00:00Z", first, preview=True
                )
                self.assertEqual(code, expected)
                self.assertEqual(text.splitlines()[4:], ["No gap to backfill."])

    def test_repeated_day(self):
        code, text = self.run_check(
            "2026-01-01T00:00Z", "2026-01-02T00:00Z", "2026-01-01"
        )
        self.assertEqual(code, 1)
        self.assertIn("Overlap of 1 day", text)

    def test_same_date_different_midnights(self):
        code, text = self.run_check(
            "2026-01-01T00:00Z", "2026-01-02T00:00Z", "2026-01-02", "Asia/Kolkata"
        )
        self.assertEqual(code, 1)
        self.assertIn("Overlap of 5:30:00", text)

    def test_spring_forward_fixed_24_hours_repeats_an_hour(self):
        code, text = self.run_check(
            "2026-03-08T05:00Z", "2026-03-09T05:00Z", "2026-03-09", "America/New_York"
        )
        self.assertEqual(code, 1)
        self.assertIn("2026-03-09T01:00:00-04:00", text)
        self.assertIn("UTC offset changed", text)
        self.assertIn("Overlap of 1:00:00 from 2026-03-09T04:00:00+00:00", text)

    def test_fall_back_fixed_24_hours_misses_an_hour(self):
        code, text = self.run_check(
            "2026-11-01T04:00Z", "2026-11-02T04:00Z", "2026-11-02", "America/New_York"
        )
        self.assertEqual(code, 1)
        self.assertIn("2026-11-01T23:00:00-05:00", text)
        self.assertIn("UTC offset changed", text)
        self.assertIn("Gap of 1:00:00 from 2026-11-02T04:00:00+00:00", text)

    def test_adjacent_local_days_cover_the_clock_change(self):
        for key, next_key, hours in [
            ("2026-03-08", "2026-03-09", 23),
            ("2026-11-01", "2026-11-02", 25),
        ]:
            with self.subTest(key=key):
                day = daily_partition(key, "America/New_York")
                utc = as_utc(day)
                self.assertEqual(utc.end - utc.start, timedelta(hours=hours))
                next_day = daily_partition(next_key, "America/New_York")
                self.assertEqual(compare(day, next_day).status, "continuous")

    def test_overlap_only_counts_shared_time(self):
        last = dg.TimeWindow(
            datetime(2026, 1, 2, 9, tzinfo=UTC), datetime(2026, 1, 2, 12, tzinfo=UTC)
        )
        result = compare(last, daily_partition("2026-01-02", "UTC"))
        self.assertEqual(result.status, "overlap")
        self.assertEqual((result.start, result.end), (last.start, last.end))

    def test_invalid_inputs_exit_with_usage_error(self):
        for args in [
            ("2026-01-01T00:00", "2026-01-02T00:00Z", "2026-01-02"),
            ("2026-01-01T00:00Z", "2026-01-02T00:00", "2026-01-02"),
            ("2026-01-02T00:00Z", "2026-01-01T00:00Z", "2026-01-02"),
            ("2026-01-01T00:00Z", "2026-01-01T00:00Z", "2026-01-02"),
            ("2026-01-01T00:00Z", "2026-01-02T00:00Z", "2025-12-31"),
            ("2026-01-01T00:00Z", "2026-01-02T00:00Z", "9999-12-31"),
            ("2026-01-01T00:00Z", "2026-01-02T00:00Z", "2026-02-30"),
            ("2026-01-01T00:00Z", "2026-01-02T00:00Z", "2026-01-02", "Mars/Olympus"),
            ("2011-12-29T10:00Z", "2011-12-30T10:00Z", "2011-12-30", "Pacific/Apia"),
        ]:
            with self.subTest(args=args), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    self.run_check(*args)
                self.assertEqual(exc.exception.code, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
