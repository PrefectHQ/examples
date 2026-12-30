import hashlib
import json
import unittest

from deleted_docs.corpus import AFTER, BEFORE, FIXTURE, load_pages


class CorpusTests(unittest.TestCase):
    def test_pinned_sources_and_bytes(self):
        fixture = json.loads(FIXTURE.read_bytes())
        self.assertEqual(set(fixture["snapshots"]), {BEFORE, AFTER})
        self.assertEqual(len(fixture["blobs"]), 19)
        for revision in (BEFORE, AFTER):
            for path, content in load_pages(revision).items():
                with self.subTest(revision=revision, path=path):
                    raw = content.encode("utf-8")
                    blob = f"blob {len(raw)}\0".encode() + raw
                    self.assertEqual(
                        hashlib.sha1(blob, usedforsecurity=False).hexdigest(),
                        fixture["snapshots"][revision][path],
                    )

    def test_original_change_set(self):
        before, after = load_pages(BEFORE), load_pages(AFTER)
        self.assertEqual(len(before), 16)
        self.assertEqual(len(after), 11)
        deleted = before.keys() - after.keys()
        self.assertEqual(
            deleted,
            {
                f"creating-a-dbt-project-in-dagster/{name}.md"
                for name in (
                    "index",
                    "set-up-dbt-project",
                    "load-dbt-models",
                    "upstream-assets",
                    "downstream-assets",
                )
            },
        )
        self.assertEqual(sum(before[p] != after[p] for p in after), 3)
        self.assertEqual(sum(before[p] == after[p] for p in after), 8)
