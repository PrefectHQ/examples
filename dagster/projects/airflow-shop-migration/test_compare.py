import io
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
from compare import compare


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.af = Path(directory.name) / "airflow.duckdb"
        self.dg = Path(directory.name) / "dagster.duckdb"
        with duckdb.connect(str(self.af)) as db:
            db.execute("CREATE SCHEMA raw")
            db.execute("""
                CREATE TABLE raw.orders AS
                SELECT printf('20261124-%05d', i) AS order_id, 'customer' AS customer_id,
                       'sku' AS sku, 'tent' AS product_name, 1 AS quantity, 399 AS unit_price,
                       'refunded' AS status, '12:00' AS ordered_at, '2026-11-24' AS order_date
                FROM range(250) orders(i)
            """)
        shutil.copyfile(self.af, self.dg)
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))

    def test_refund_simulation_preserves_both_databases(self):
        self.assertFalse(compare(self.af, self.dg, simulate_refund=True))
        output = self.output.getvalue()
        self.assertEqual(output.count("20261124-00033"), 2)
        self.assertIn("refunded", output)
        self.assertIn("paid", output)
        self.assertTrue(compare(self.af, self.dg))

    def test_duplicate_is_visible(self):
        with duckdb.connect(str(self.dg)) as db:
            db.execute("INSERT INTO raw.orders SELECT * FROM raw.orders LIMIT 1")
        self.assertFalse(compare(self.af, self.dg))
        self.assertIn("extra", self.output.getvalue())

    def test_matching_incomplete_loads_fail(self):
        for change in (
            "UPDATE raw.orders SET order_id = 'same'",
            "DELETE FROM raw.orders",
        ):
            with self.subTest(change=change):
                for path in (self.af, self.dg):
                    with duckdb.connect(str(path)) as db:
                        db.execute(change)
                self.assertFalse(compare(self.af, self.dg))

    def test_missing_database_is_not_created(self):
        missing = self.dg.with_name("missing.duckdb")
        self.assertFalse(compare(self.af, missing))
        self.assertFalse(missing.exists())

    def test_same_file_is_not_a_migration(self):
        self.assertFalse(compare(self.af, self.af))
