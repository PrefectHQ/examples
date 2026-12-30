"""An upgrade can leave a valid query with an empty date range."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

import skill

import main

QUERY = """SELECT COUNT(*) FROM orders
WHERE created_at >= '{{ data_interval_start }}'
  AND created_at < '{{ data_interval_end }}'"""

DAILY = """
    from airflow.sdk import DAG
    from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator as Query
    with DAG("daily", schedule="0 2 * * *"):
        Query(task_id="count", sql="sql/orders.sql")
"""


class SilentDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = os.environ.get("SKILLS_REPO")
        cls.modules = skill.load_skill(Path(repo) if repo else None)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "dags/sql").mkdir(parents=True)

    def scan(self, workflow=DAILY, query=QUERY):
        (self.root / "dags/sql/orders.sql").write_text(query)
        (self.root / "dags/work.py").write_text(dedent(workflow))
        return main.scan(self.root, *self.modules)

    def test_shared_query_attributes_only_cron_owners(self):
        result = self.scan(
            DAILY
            + """
    with DAG("weekly", schedule="@weekly"):
        Query(task_id="count", sql="sql/orders.sql")
    with DAG("manual", schedule=None):
        Query(task_id="count", sql="sql/orders.sql")
"""
        )
        (hit,) = result["findings"]
        self.assertEqual((hit["code"], hit["severity"]), ("empty-window", "review"))
        self.assertEqual((hit["file"], hit["line"]), ("dags/sql/orders.sql", 2))
        self.assertEqual(hit["dags"], ["daily", "weekly"])
        self.assertIn("zero rows", hit["action"])
        self.assertEqual([d["upgrade_points"] for d in result["dags"]], [1, 1, 0])

    def test_inline_counts_window_once_and_preserves_other_date_use(self):
        source = dedent(DAILY).replace('"sql/orders.sql"', f'"""{QUERY}"""')
        source += '    path = "output/{{ ds }}.csv"\n'
        report = self.scan(source)
        self.assertEqual(
            [(h["code"], h["line"]) for h in report["findings"]],
            [("empty-window", 6), ("cron-date", 8)],
        )
        self.assertEqual(report["dags"][0]["upgrade_points"], 2)

    def test_same_line_does_not_suppress_a_separate_date_read(self):
        sql = QUERY.replace("\n", " ")
        source = DAILY.replace('"sql/orders.sql"', repr(sql))
        report = self.scan(source)
        self.assertEqual([h["code"] for h in report["findings"]], ["empty-window"])
        report = self.scan(source.replace("COUNT(*)", "'{{ ds }}'"))
        self.assertCountEqual(
            [h["code"] for h in report["findings"]], ["empty-window", "cron-date"]
        )

    def test_multiple_literal_owners_share_query_and_task(self):
        (self.root / "dags/partitions.py").write_text(
            "from airflow.sdk import task\n@task\ndef day(data_interval_start=None):\n    return data_interval_start.date()\n"
        )
        report = self.scan("""
            from airflow.sdk import DAG
            from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
            from partitions import day
            for dc in ("east", "west"):
                with DAG(dag_id=f"daily_{dc}", schedule="@daily"):
                    SQLExecuteQueryOperator(task_id="count", sql="sql/orders.sql")
                    day()
        """)
        observed = {h["code"]: h["dags"] for h in report["findings"]}
        self.assertEqual(
            observed,
            {
                "empty-window": ["daily_east", "daily_west"],
                "report-day": ["daily_east", "daily_west"],
            },
        )

    def test_bad_encoding_is_assigned_to_sql_instead_of_python(self):
        self.scan()
        (self.root / "dags/sql/orders.sql").write_bytes(b"select \xff")
        report = main.scan(self.root, *self.modules)
        self.assertEqual(
            report["incomplete"], ["dags/sql/orders.sql: could not parse file"]
        )
        self.assertFalse(report["findings"])

    def test_corrected_bound_or_different_predicate(self):
        for sql in (
            QUERY.replace("data_interval_start", "data_interval_end.subtract(days=1)"),
            QUERY.replace("created_at <", "processed_at <"),
            QUERY.replace("created_at <", "created_at <="),
            QUERY.replace("AND", "OR"),
            QUERY.replace("data_interval_end", "params.data_interval_end"),
            QUERY.replace("data_interval_start", "data_interval_start | ds"),
            "/*" + QUERY + "*/",
            "-- " + QUERY.replace("\n", " "),
            QUERY[:-4],
            QUERY + " + INTERVAL '1 day'",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(self.scan(query=sql)["findings"])

    def test_no_other_operator_or_explicit_timetable(self):
        for source in (
            DAILY.replace('"0 2 * * *"', "CronDataIntervalTimetable('@daily')"),
            DAILY.replace('"0 2 * * *"', "None"),
            DAILY.replace('"0 2 * * *"', "get_schedule()"),
            DAILY.replace("airflow.providers.common.sql.operators.sql", "other"),
            DAILY.replace("sql/orders.sql", "../orders.sql"),
            DAILY.replace("sql/orders.sql", "not-found.sql"),
        ):
            with self.subTest(source=source):
                self.assertFalse(self.scan(source)["findings"])


if __name__ == "__main__":
    unittest.main()
