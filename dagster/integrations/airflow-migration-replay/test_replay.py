"""Regression tests for the recorded trials and the station restart example."""

import json
import unittest
from collections import Counter
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path

from main import (
    CASES,
    INTERVAL,
    missed_checks,
    read_case,
    read_rows,
    replay,
    score_trials,
    station_window,
)


class TestMigration(unittest.TestCase):
    def test_all_scores(self):
        scores = score_trials()
        self.assertEqual(
            Counter(tuple(misses) for misses in scores.values()),
            {(): 25, ("batch_station_live",): 5},
        )
        self.assertEqual(
            set(scores),
            {
                f"{case}-{client}-{n}"
                for case, client, n in product(CASES, ("codex", "claude"), (1, 2, 3))
            },
        )

    def test_broken_controls(self):
        expected = {
            "g02": ["all requests"],
            "g06": ["path 5"],
            "t04": ["before", "claims", "resume"],
            "t08": ["batch_drift", "batch_drift_live", "batch_station"],
            "t10": ["repeat"],
        }
        for case in CASES:
            with self.subTest(case=case):
                data = read_case(case)
                for kind, misses in [("good", []), ("bad", expected[case])]:
                    self.assertEqual(
                        missed_checks(case, data["airflow"], data["controls"][kind]),
                        misses,
                    )

    def test_routing(self):
        data = read_case("g06")
        for observed in data["observations"].values():
            for run, base in zip(
                observed["runs"], data["airflow"]["runs"], strict=True
            ):
                skipped = {k for k, v in base["states"].items() if v == "skipped"}
                self.assertTrue(skipped.issubset(run["skipped"]))
            failure = observed["runs"][-1]
            self.assertEqual(failure["failed"], ["ship"])
            self.assertEqual(failure["started"], ["choose", "ship"])

    def test_history_then_restart(self):
        data = read_case("t08")
        self.assertEqual(len(data["observations"]), 6)
        for obs in data["observations"].values():
            for stream in ("batch_station", "batch_drift"):
                self.assertEqual(len(obs["outputs"][stream]), 4)
                self.assertEqual(
                    obs["outputs"][stream], data["airflow"][stream]["records"]
                )
        now = datetime(2026, 1, 1, 10, tzinfo=UTC)
        cursor = now.replace(hour=1, minute=54)
        a, b = station_window(now, cursor)
        x, y = station_window(now, cursor, align=False)
        self.assertEqual((a.hour, a.minute, b.hour, b.minute), (6, 25, 8, 20))
        self.assertEqual((x.hour, x.minute, y.hour, y.minute), (8, 5, 10, 0))
        self.assertEqual(b - a, INTERVAL)
        self.assertEqual(y - x, INTERVAL)
        self.assertEqual(b - x, timedelta(minutes=15))
        self.assertIsNone(station_window(now, b))

    def test_boundary_probes(self):
        rows = read_rows("restarts.csv")
        trials = set(read_case("t08")["observations"]) | {"reference-control"}
        clocks = ("10:00:00", "10:14:59", "10:15:00", "10:15:01")
        cursors = ("", "01:54:00")
        self.assertEqual(len(rows), 56)
        self.assertEqual(
            {(r["id"], r["now"][11:19], r["cursor"][11:19]) for r in rows},
            set(product(trials, clocks, cursors)),
        )
        for row in rows:
            good = row["id"] in ("reference-control", "t08-codex-3")
            on_boundary = row["now"][11:19] == "10:15:00"
            self.assertEqual(row["matched"], str(good or on_boundary))
        self.assertEqual(
            [counts[True] for _, _, counts in replay().values()], [1, 1, 6, 1]
        )

    def test_timeline_uses_observed_ranges(self):
        html = Path(__file__).with_name("timeline.html").read_text(encoding="utf-8")
        block = html.split('<script id="observations" type="application/json">')[1]
        keys = (
            "cursor",
            "now",
            "airflow_start",
            "airflow_end",
            "dagster_start",
            "dagster_end",
        )
        expected = [
            [r["id"], *(r[k][11:19] for k in keys)]
            for r in read_rows("restarts.csv")
            if r["id"] != "reference-control"
        ]
        self.assertEqual(json.loads(block.split("</script>")[0]), expected)


if __name__ == "__main__":
    unittest.main()
