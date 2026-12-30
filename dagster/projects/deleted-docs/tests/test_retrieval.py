import unittest

from deleted_docs.benchmark import measure, run
from deleted_docs.corpus import blob_id
from deleted_docs.defs.assets.index import matches_snapshot
from deleted_docs.search import CHUNK_SIZE, build, search, update_only


class IndexTests(unittest.TestCase):
    def test_replace_shorter_page_without_erasing_omitted_sources(self):
        original = build({"a": "old " * (CHUNK_SIZE + 1), "b": "unrelated"})
        self.assertIn(("a", 1), original)
        self.assertEqual(
            update_only(original, {"a": "current"}),
            {("a", 0): "current", ("b", 0): "unrelated"},
        )
        self.assertIn(("a", 1), original)

    def test_full_snapshot_checks_more_than_the_page_count(self):
        pages = {"a": "current"}
        for candidate, mismatch in (
            ({}, "missing_chunks"),
            ({("a", 0): "old"}, "changed_chunks"),
            ({("a", 0): "current", ("a", 1): "leftover"}, "extra_chunks"),
        ):
            with self.subTest(mismatch=mismatch):
                check = matches_snapshot(
                    candidate_index=candidate,
                    current_pages=pages,
                    source_inventory={"a": blob_id("current")},
                )
                self.assertFalse(check.passed)
                self.assertEqual(check.metadata[mismatch].value, 1)

    def test_ties_are_ordered_and_zero_score_chunks_are_not_returned(self):
        index = build({path: "topic" for path in "fedcba"} | {"other": "unrelated"})
        self.assertEqual(search(index, "Topic"), [(path, 0) for path in "abcde"])
        self.assertEqual(search(index, "absent"), [])
        self.assertEqual(search({}, "topic"), [])

    def test_empty_search_does_not_count_as_success(self):
        empty = measure({}, set(), {})
        self.assertEqual(empty["total_hits"], 0)
        self.assertEqual(empty["target_paths"], 0)


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run()
        cls.results = cls.report["results"]

    def test_blocking_check_leaves_the_previous_snapshot_available(self):
        blocked = self.report["checks"]["update"]
        self.assertFalse(blocked["published"])
        self.assertEqual(len(blocked["retired_pages"]), 5)
        self.assertEqual(blocked["extra_chunks"], 36)
        self.assertEqual(self.results["Update only"]["chunks"], 143)
        self.assertEqual(self.results["While blocked"]["chunks"], 144)
        self.assertEqual(self.results["While blocked"]["affected"], 6)

    def test_all_five_tutorial_probes_and_one_current_probe_are_affected(self):
        update = self.results["Update only"]
        self.assertEqual(update["total_hits"], 50)
        self.assertEqual(update["retired_hits"], 22)
        self.assertEqual(update["distinct_retired"], 5)
        self.assertEqual(update["affected"], 6)
        self.assertEqual(update["retired_first"], 5)
        self.assertEqual(
            [sum(h["retired"] for h in q["hits"]) for q in update["queries"]],
            [5, 2, 4, 5, 5, 0, 0, 1, 0, 0],
        )
        cloud = update["queries"][7]
        self.assertEqual(cloud["hits"][0]["page"], "dbt-cloud.md")
        self.assertTrue(cloud["hits"][2]["retired"])

    def test_a_matching_page_path_can_still_return_old_content(self):
        self.assertEqual(self.results["While blocked"]["target_paths"], 5)
        self.assertEqual(self.results["While blocked"]["matching_targets"], 2)
        self.assertEqual(self.results["Update only"]["matching_targets"], 5)
        self.assertEqual(self.results["After repair"]["matching_targets"], 5)

    def test_repair_and_no_deletion_control_can_publish(self):
        for label in ("repair", "unchanged"):
            self.assertTrue(self.report["checks"][label]["published"])
        repaired = self.results["After repair"]
        self.assertEqual(repaired, self.results["Clean rebuild"])
        self.assertEqual(repaired["chunks"], 107)
        self.assertEqual(repaired["retired_hits"], 0)
        for row in self.results.values():
            self.assertEqual(row["target_paths"], 5)
            self.assertEqual(len(row["unrelated_hits"]), 3)
