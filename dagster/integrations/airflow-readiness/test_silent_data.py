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

FORMATTED = """SELECT COUNT(*), COALESCE(SUM(c.cents), 0)
FROM claims AS c LEFT JOIN withdrawals AS w ON w.claim_id = c.id
WHERE w.claim_id IS NULL
  AND c.minute >= '{{ data_interval_start.strftime("%Y%m%d%H%M") }}'
  AND c.minute < '{{ data_interval_end.strftime("%Y%m%d%H%M") }}'"""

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

    def test_formatted_sql_linked_to_named_duration_and_imported_cron(self):
        (self.root / "dags/policy.py").write_text('CYCLE = "0 3 1,16 * *"\n')
        report = self.scan(
            """
            from airflow.sdk import DAG
            from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator as Query
            from datetime import timedelta
            from policy import CYCLE as pay_period
            PERIOD = timedelta(days=1, hours=2)
            with DAG("unpaid", schedule=PERIOD, catchup=True):
                Query(task_id="count", sql="sql/orders.sql")
            with DAG("receivables", schedule=pay_period):
                Query(task_id="balance", sql="sql/orders.sql")
            with DAG("manual", schedule=None):
                Query(task_id="count", sql="sql/orders.sql")
        """,
            FORMATTED,
        )
        window, cadence = sorted(report["findings"], key=lambda h: h["file"])
        self.assertEqual(
            (window["code"], window["severity"]), ("empty-window", "review")
        )
        self.assertEqual((window["file"], window["line"]), ("dags/sql/orders.sql", 4))
        self.assertEqual(window["dags"], ["receivables", "unpaid"])
        self.assertEqual(
            (cadence["code"], cadence["dags"]), ("delta-schedule", ["unpaid"])
        )

    def test_named_schedule_must_be_unambiguous(self):
        source = DAILY.replace('"0 2 * * *"', "CYCLE")
        source = "    from policy import CYCLE\n" + source
        helper = self.root / "dags/policy.py"
        for policy in (
            'CYCLE = "@once"',
            'CYCLE = "@continuous"',
            'CYCLE = CronDataIntervalTimetable("@daily")',
            'CYCLE = "@weekly"\nCYCLE = read_schedule()',
            'CYCLE = "not a real cron interval"',
            "CYCLE = None",
        ):
            with self.subTest(policy=policy):
                helper.write_text(policy)
                self.assertFalse(self.scan(source)["findings"])
        helper.write_text('CYCLE = "@daily"')
        self.assertFalse(
            self.scan(source.replace("with DAG", "CYCLE = None\n    with DAG"))[
                "findings"
            ]
        )
        (self.root / "policy.py").write_text('CYCLE = "@daily"')
        self.assertFalse(self.scan(source)["findings"])

    def test_formatted_bounds_require_identical_transformation(self):
        for sql in (
            FORMATTED.replace("%Y%m%d%H%M", "%Y%m%d", 1),
            FORMATTED.replace(
                "data_interval_start.", "data_interval_start.subtract(days=1)."
            ),
            FORMATTED.replace("c.minute <", "w.minute <"),
            'SELECT "' + QUERY + ';"',
            "SELECT $$" + QUERY + ";$$",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(self.scan(query=sql)["findings"])
        for suffix in (" | ds", ".isoformat()", '.strftime("%Y-%m-%d")'):
            sql = QUERY.replace(" }}", suffix + " }}")
            source = DAILY.replace('"sql/orders.sql"', repr(sql.replace("\n", " ")))
            with self.subTest(suffix=suffix):
                (hit,) = self.scan(source)["findings"]
                self.assertEqual(hit["code"], "empty-window")

    def test_exact_quoted_columns_and_either_predicate_order(self):
        for column in (
            '"created_at"',
            'o."created_at"',
            '"o"."created_at"',
            "o.created_at",
        ):
            lower = column + " >= '{{ data_interval_start | ts }}'"
            upper = column + " < '{{ data_interval_end | ts }}'"
            for first, second in ((lower, upper), (upper, lower)):
                sql = f"SELECT * FROM orders o\nWHERE {first}\n AND {second}"
                with self.subTest(sql=sql):
                    (hit,) = self.scan(query=sql)["findings"]
                    self.assertEqual((hit["code"], hit["line"]), ("empty-window", 2))
                    source = DAILY.replace(
                        '"sql/orders.sql"', repr(sql.replace("\n", " "))
                    )
                    (inline,) = self.scan(source)["findings"]
                    self.assertEqual(inline["code"], "empty-window")

    def test_reversed_predicates_must_still_form_one_half_open_range(self):
        sql = """SELECT * FROM orders o WHERE o."created_at" < '{{ data_interval_end }}'
        AND o."created_at" >= '{{ data_interval_start }}'"""
        for other in (
            sql.replace(" < ", " <= "),
            sql.replace(" >= ", " > "),
            sql.replace("AND o.", "AND x."),
            sql.replace('"created_at"', '"Created_at"', 1),
            sql.replace("data_interval_end", "data_interval_start"),
            sql.replace("data_interval_start", "data_interval_end"),
            sql.replace("data_interval_end", "data_interval_end | ts"),
            sql.replace("AND", "OR"),
            sql + " + INTERVAL '1 day'",
            "/* " + sql + " */",
            "-- " + sql.replace("\n", " "),
            "SELECT '" + sql.replace("'", "''") + ";'",
            "SELECT $$" + sql + ";$$",
        ):
            with self.subTest(sql=other):
                self.assertFalse(self.scan(query=other)["findings"])

    def test_corrected_or_custom_duration_has_no_sql_warning(self):
        for schedule in (
            "DeltaDataIntervalTimetable(timedelta(hours=26))",
            "custom.timedelta(hours=26)",
            "CronDataIntervalTimetable('@daily')",
        ):
            with self.subTest(schedule=schedule):
                source = DAILY.replace('"0 2 * * *"', schedule)
                self.assertFalse(self.scan(source, FORMATTED)["findings"])

    def test_python_task_only_when_both_direct_bounds_reach_sql(self):
        source = """
            from airflow.sdk import DAG
            from airflow.providers.standard.operators.python import PythonOperator as Run
            def aggregate(**kwargs):
                lo = kwargs['data_interval_start']
                hi = kwargs['data_interval_end']
                sql = f"SELECT id FROM facts WHERE at >= '{lo:%F}' AND at < '{hi:%F}'"
                db.execute(sql)
            with DAG("batch", schedule="@daily"):
                Run(task_id="load", python_callable=aggregate)
            with DAG("other", schedule="@daily"):
                pass
        """

        def risks(code):
            return [
                hit
                for hit in self.scan(code)["findings"]
                if hit["code"] == "empty-window"
            ]

        (hit,) = risks(source)
        self.assertEqual((hit["line"], hit["dags"]), (7, ["batch"]))
        for other in (
            source.replace(
                "lo = kwargs['data_interval_start']",
                "lo = kwargs['data_interval_end'] - days",
            ),
            source.replace("hi:%F", "hi:%Y"),
            source.replace("lo = ", "lo = today\n                lo = "),
            source.replace("db.execute(sql)", "print(sql)"),
            source.replace(
                "db.execute(sql)", "sql = safe\n                db.execute(sql)"
            ),
            source.replace("SELECT", "-- SELECT"),
            source.replace("**kwargs", "kwargs"),
            source.replace("python_callable=", "op_kwargs=overrides, python_callable="),
            source.replace("airflow.providers.standard.operators.python", "custom"),
            source.replace('schedule="@daily"', "schedule=None", 1),
        ):
            with self.subTest(source=other):
                self.assertFalse(risks(other))

    def test_explicit_python_dag_and_nested_task(self):
        source = """
            from datetime import timedelta
            from airflow import DAG
            from airflow.operators.python import PythonOperator
            export = DAG("export", schedule_interval=timedelta(hours=2))
            def fetch(data_interval_start, data_interval_end):
                db.execute(f"SELECT * FROM facts WHERE at >= '{data_interval_start}' AND at < '{data_interval_end}'")
            step = PythonOperator(dag=export, python_callable=fetch)
        """
        nested = """
            from airflow.sdk import dag, task
            @dag(schedule="@daily")
            def export():
                @task()
                def fetch(data_interval_start=None, data_interval_end=None):
                    db.execute(f"SELECT * FROM facts WHERE at >= '{data_interval_start}' AND at < '{data_interval_end}'")
                fetch()
            export()
        """
        for code in (source, nested):
            with self.subTest(source=code):
                (hit,) = (
                    h
                    for h in self.scan(code)["findings"]
                    if h["code"] == "empty-window"
                )
                self.assertEqual(hit["dags"], ["export"])
        for code in (
            source.replace("dag=export", "dag=manual"),
            source.replace(
                "db.execute(",
                "data_interval_start = yesterday\n                db.execute(",
            ),
            nested.replace("fetch()", "pass"),
            nested.replace("fetch()", "fetch(data_interval_start=manual)"),
        ):
            with self.subTest(source=code):
                self.assertFalse(
                    [
                        h
                        for h in self.scan(code)["findings"]
                        if h["code"] == "empty-window"
                    ]
                )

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
