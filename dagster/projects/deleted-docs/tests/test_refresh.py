import unittest
from unittest.mock import patch

from deleted_docs.corpus import AFTER, BEFORE, blob_id, inventory, load_pages
from deleted_docs.defs.assets.index import matches_snapshot
from deleted_docs.recovery import LocalRefresh
from deleted_docs.search import CHUNK_SIZE, build, search, update_only, versions, words


class SourceTests(unittest.TestCase):
    def test_equal_search_terms_can_mean_different_things(self):
        for live, broken in (
            ("--cpu=50%", "--cpu=50"),
            ("if amount >= 0:", "if amount <= 0:"),
            ("use Foo()", "use foo()"),
            ("1.23", "1 23"),
            ("\treturn 1", "return 1"),
        ):
            with self.subTest(broken=broken):
                self.assertEqual(words(live), words(broken))
                result = matches_snapshot(
                    candidate_index=build({"doc": broken}),
                    current_pages={"doc": live},
                    source_inventory={"doc": blob_id(live)},
                )
                self.assertFalse(result.passed)
                self.assertEqual(result.metadata["changed_chunks"].value, 1)

    def test_lossless_reassembly_even_without_search_terms(self):
        text = (
            "---\ntitle: hidden\n---\n" + ("a " * CHUNK_SIZE) + "→🧪\tß\n--cpu=50%\r\n"
        )
        pages = {"unicode": text, "empty": "", "symbols": "!!"}
        index = build(pages)
        self.assertEqual(versions(index), {k: blob_id(v) for k, v in pages.items()})
        self.assertEqual(search(index, "hidden"), [])
        self.assertEqual(search(index, "cpu"), [("unicode", 1)])
        self.assertEqual(search(build({"blank": "!"}), "cpu"), [])

    def test_only_changed_sources_are_rechunked(self):
        before = build({"a": "same", "b": "old", "c": "retired"})
        changes = {"b": "new", "d": "new"}
        with patch("deleted_docs.search.build", wraps=build) as stage:
            update_only(before, {"a": "same", **changes})
        stage.assert_called_once_with(changes)

    def test_feed_cannot_self_certify(self):
        expected = {"doc": blob_id("--cpu=50%")}
        for feed, key in (
            ({}, "missing_pages"),
            ({"doc": "--cpu=50"}, "wrong_version"),
            ({"doc": "--cpu=50%", "extra": "added"}, "unexpected_pages"),
        ):
            with self.subTest(key=key):
                check = matches_snapshot(
                    candidate_index=build(feed),
                    current_pages=feed,
                    source_inventory=expected,
                )
                self.assertFalse(check.passed)
                self.assertTrue(check.metadata[key].value)


class RecoveryTests(unittest.TestCase):
    def test_block_then_recover_without_a_new_publisher_revision(self):
        old, new = load_pages(BEFORE), load_pages(AFTER)
        expected = inventory(AFTER)
        partial = new.copy()
        del partial["reference.md"]
        loop = LocalRefresh(old)
        blocked = loop.tick(expected, partial)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["check"]["missing_pages"], ["reference.md"])
        self.assertEqual(loop.live, build(old))
        self.assertEqual(
            versions(loop.readable()),
            {p: expected[p] for p in old if old[p] == new.get(p)},
        )
        self.assertEqual(blocked["available"], 8)
        self.assertEqual(loop.tick(expected, partial)["status"], "skipped")
        recovered = loop.tick(expected, new)
        self.assertEqual(recovered["status"], "published")
        self.assertEqual(len(recovered["updated"]), 3)
        self.assertEqual(len(recovered["removed"]), 5)
        self.assertEqual(recovered["reused"], 8)
        self.assertEqual(loop.readable(), build(new))
        self.assertEqual(loop.tick(expected, new)["status"], "skipped")

    def test_manifest_change_without_import_change_invalidates_reads(self):
        loop = LocalRefresh({"a": "x", "b": "keep"})
        expected = versions(loop.live)
        self.assertEqual(
            loop.tick(expected, {"a": "x", "b": "keep"})["status"], "published"
        )
        expected["a"] = blob_id("X")
        self.assertEqual(
            loop.tick(expected, {"a": "x", "b": "keep"})["status"], "blocked"
        )
        self.assertEqual(loop.readable(), build({"b": "keep"}))
        self.assertEqual(
            loop.tick(expected, {"a": "X", "b": "keep"})["status"], "published"
        )
