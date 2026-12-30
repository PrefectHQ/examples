"""Check the study design, grading order and published tables."""

import csv
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import figures

import main


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = main.load_cases()
        with (main.ROOT / "pairs.csv").open(newline="") as stream:
            cls.records = list(csv.DictReader(stream))
        cls.trials = main.regrade(cls.cases, cls.records)
        cls.pairs = main.paired(cls.trials)

    def test_pair_coverage(self):
        self.assertEqual(len(self.trials), 720)
        self.assertEqual(len(self.pairs), 360)
        self.assertEqual(len({(t["workflow"], t["source"]) for t in self.trials}), 236)
        self.assertEqual(sum(p["identical"] for p in self.pairs), 196)
        for bad in (self.records[:-1], [*self.records, self.records[0]]):
            with self.assertRaises(ValueError):
                main.regrade(self.cases, bad)
        with self.assertRaises(ValueError):
            main.paired(self.trials[1:])

    def test_precise_grading_order(self):
        base = {
            "shape": {"dag": {"a": []}},
            "observed": {"cents": 1450},
            "loaded": True,
        }
        self.assertEqual(main.grade(base, {"loaded": False}), "load")
        self.assertEqual(
            main.grade(base, dict(base, shape={}, error="KeyError")), "graph"
        )
        self.assertEqual(main.grade(base, dict(base, error="TypeError")), "execution")
        self.assertEqual(
            main.grade(base, dict(base, observed={"cents": 900})), "output"
        )
        self.assertEqual(main.grade(base, base), "pass")

    def test_first_attempts(self):
        self.assertEqual(
            main.counts(self.pairs),
            {
                (True, True): 251,
                (False, False): 99,
                (True, False): 4,
                (False, True): 6,
            },
        )
        changed = [p for p in self.pairs if not p["control"]]
        self.assertEqual(len(changed), 270)
        for arm in main.ARMS:
            self.assertEqual(sum(p[arm] for p in changed), 179)
        self.assertEqual(main.interval(self.pairs), (-1.1, 2.2))

    def test_prompt_and_guidance(self):
        self.assertEqual(
            Counter(c["guidance"] for c in self.cases.values()),
            {"rule": 3, "inventory": 4, "none": 13},
        )
        for case in self.cases.values():
            ruff = main.prompt(case, "ruff")
            plus = main.prompt(case, "plus")
            notes = "\n".join(case["checker"]) or "None."
            self.assertEqual(
                plus,
                ruff
                + "\nReadiness checker diagnostics for the same code:\n"
                + notes
                + "\n",
            )
            self.assertIn(case["starter"]["workflows.py"], ruff)
        rules = [p for p in self.pairs if p["guidance"] == "rule"]
        self.assertEqual(main.counts(rules), {(True, True): 36, (False, False): 18})

    def test_date_filter_replay(self):
        original = main.paired(self.trials, "before")
        self.assertEqual(
            [sum(p[arm] for p in original) for arm in main.ARMS], [253, 254]
        )
        updated = [t for t in self.trials if t["before"] != t["outcome"]]
        self.assertEqual(len(updated), 5)
        self.assertEqual(
            {(t["workflow"], t["model"], t["before"], t["outcome"]) for t in updated},
            {("t05", "gpt-6.3-astra", "execution", "pass")},
        )
        self.assertEqual(
            {(t["arm"], t["rep"]) for t in updated},
            {("plus", 1), ("plus", 2), ("plus", 3), ("ruff", 2), ("ruff", 3)},
        )

    def test_refund_discrepancy(self):
        case = self.cases["g02"]
        sample = case["example"]
        index = case["probes"]["requests"].index(sample["request"])
        submitted = case["sources"][sample["source"]]

        def totals(name):
            return case["observations"][name]["observed"]["totals"][index]

        self.assertEqual(totals(case["baseline"]), {"cents": 1450, "count": 3})
        self.assertEqual(totals(submitted["observation"]), {"cents": 900, "count": 2})
        self.assertEqual(main.evaluate(case, submitted)["outcome"], "output")

    def test_warning_vs_diagnosis(self):
        stats = main.signals(self.trials)
        self.assertEqual(
            {k: c.total() for k, c in stats.items()},
            {"pass": 512, "load": 127, "graph": 4, "execution": 23, "output": 54},
        )
        self.assertEqual(stats["output"][False, False], 19)
        loads = [t for t in self.trials if t["outcome"] == "load"]
        self.assertEqual(sum(t["checker_warning"] for t in loads), 91)
        self.assertEqual(sum(t["import_match"] for t in loads), 90)
        self.assertEqual(sum(t["airflow_dag"] for t in loads), 77)
        self.assertFalse(any(t["ruff_same_line"] for t in loads))
        self.assertEqual(
            len({(t["workflow"], t["source"]) for t in loads if t["import_match"]}), 31
        )

    def test_charts_are_current(self):
        with TemporaryDirectory() as temp:
            output = Path(temp)
            scores = {
                m: main.counts(p for p in self.pairs if p["model"] == m)
                for m in main.MODELS
            }
            figures.draw(
                output, main.MODELS, scores, main.OUTCOMES, main.signals(self.trials)
            )
            for name in ("paired.svg", "signals.svg"):
                self.assertEqual(
                    (main.ROOT / "charts" / name).read_text(),
                    (output / name).read_text(),
                )


if __name__ == "__main__":
    unittest.main()
