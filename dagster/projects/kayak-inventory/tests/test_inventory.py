"""Exercise the feed, Dagster assets, search index and shopper's decision locally."""

import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from kayak_inventory.definitions import (
    Store,
    current_count,
    find_kayak,
    inventory_table,
    product_search_index,
    store_export,
)

from main import CALL_STORE, answer, at, availability, rebuild


class InventoryTest(unittest.TestCase):
    def test_freshness_belongs_to_the_delivery(self):
        policy = store_export.get_asset_spec().freshness_policy
        self.assertEqual(policy.fail_window.to_timedelta(), timedelta(minutes=15))
        self.assertEqual(inventory_table.dependency_keys, {store_export.key})
        self.assertEqual(product_search_index.dependency_keys, {inventory_table.key})

    def test_failed_feed_and_recovery(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(directory=directory)
            first, passed = rebuild(root, at(9, 0), delivery=1)
            self.assertTrue(passed)
            original = store.export.read_bytes()
            self.assertEqual(answer(first, at(9, 8)), "1 left in aisle 12.")
            # No pipeline run between these two queries.
            self.assertEqual(
                answer(first, at(9, 15) - timedelta(seconds=1)), "1 left in aisle 12."
            )
            self.assertEqual(answer(first, at(9, 15)), CALL_STORE)

            old, passed = rebuild(root, at(10, 29))
            self.assertFalse(passed)
            self.assertEqual(store.export.read_bytes(), original)
            self.assertEqual(old["counted_at"], at(9, 0).isoformat())
            self.assertEqual(old["built_at"], at(10, 29).isoformat())
            self.assertEqual(availability(old), "1 left in aisle 12.")
            self.assertEqual(answer(old, at(10, 30)), CALL_STORE)

            new, passed = rebuild(root, at(10, 31), delivery=0)
            self.assertTrue(passed)
            self.assertEqual(answer(new, at(10, 31)), "Out of stock.")
            self.assertEqual(answer(find_kayak(store), at(10, 31)), "Out of stock.")
            # A cached result from before the repair still has its original age.
            self.assertEqual(answer(old, at(10, 31)), CALL_STORE)

    def test_missing_and_unreliable_counts(self):
        now = at(10, 30)
        self.assertEqual(answer(None, now), CALL_STORE)
        for stamp in (
            None,
            "",
            "invalid",
            "2026-06-01T10:29:00",
            at(10, 31).isoformat(),
        ):
            with self.subTest(counted_at=stamp):
                self.assertFalse(current_count(stamp, now))

    def test_uses_elapsed_time_across_day_and_offset_changes(self):
        self.assertTrue(current_count("2026-05-31T23:57:00-09:00", at(9, 0)))
        self.assertFalse(current_count("2026-05-31T23:45:00-09:00", at(9, 0)))
