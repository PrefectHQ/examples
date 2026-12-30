"""A named neighbor must not mask an omitted workflow."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import skill

import main


class CoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = os.environ.get("SKILLS_REPO")
        cls.modules = skill.load_skill(Path(repo) if repo else None)

    def scan(self, source, ruff=False):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "orders.py").write_text(
                'from airflow.sdk import DAG\nwith DAG("daily", schedule="@daily"): pass\n'
                + source
                + "\n"
            )
            return main.scan(root, *self.modules, ruff=ruff)

    def test_mixed_coverage_is_partial(self):
        for extra, line in (
            ('from airflow.sdk import DAG as Flow\nwith Flow("orders"): pass', 4),
            (
                'from airflow.sdk import dag as flow\n@flow(dag_id="jobs")\ndef jobs(): pass\njobs()',
                4,
            ),
            ('hourly: DAG = DAG("hourly", schedule="@hourly")', 3),
            ("from airflow.models import DAG as Flow\nother = Flow(runtime_id())", 4),
        ):
            with self.subTest(extra=extra):
                report = self.scan(extra)
                self.assertEqual([d["dag_id"] for d in report["dags"]], ["daily"])
                (notice,) = report["incomplete"]
                self.assertIn(f"orders.py:{line}: DAG declaration missing", notice)
                self.assertIn("Partial inventory", main.render(report))

    def test_missing_owner_does_not_inflate_recognized_neighbor(self):
        extra = (
            "from airflow.sdk import DAG as Flow\n"
            'with Flow("missed", schedule_interval="@hourly"):\n'
            '    output = "{{ ds }}"'
        )
        for ruff in (False, True):
            with self.subTest(ruff=ruff):
                report = self.scan(extra, ruff=ruff)
                self.assertTrue(report["incomplete"])
                self.assertTrue(report["findings"])
                self.assertFalse(any(f["dags"] for f in report["findings"]))
                self.assertEqual(report["dags"][0]["upgrade_points"], 0)

    def test_named_cron_matches_literal_template_behavior(self):
        report = self.scan(
            'CYCLE = "@daily"\nwith DAG("other", schedule=CYCLE):\n'
            '    path = "report_{{ ds }}.csv"'
        )
        (finding,) = report["findings"]
        self.assertEqual((finding["code"], finding["dags"]), ("cron-date", ["other"]))

    def test_notification_dates_are_not_business_dates(self):
        setup = (
            "from airflow.providers.slack.notifications.slack import send_slack_notification as send\n"
            "from airflow.providers.slack.operators.slack_webhook import SlackWebhookOperator as Alert\n"
        )
        for body, expected in (
            ('send(text="{{ logical_date }}")', []),
            ('Alert(task_id="alert", message="{{ ds }}")', []),
            ('send(text="{{ ds }}"); path = "output/{{ ds }}"', ["cron-date"]),
            ('send(text="{{ execution_date }}")', ["removed-context"]),
            ('send = custom\nsend(text="{{ ds }}")', ["cron-date"]),
            (
                'with DAG("manual", schedule=None): send(text="{{ ds }}")',
                ["manual-date"],
            ),
        ):
            with self.subTest(body=body):
                report = self.scan(setup + body)
                self.assertEqual([f["code"] for f in report["findings"]], expected)

    def test_config_alias_can_mutate_id(self):
        report = self.scan(
            "class Config:\n    def __init__(self, name):\n"
            "        self.dag_id = name\n        other = self\n"
            '        other.dag_id = "west"\n'
            'source = Config(name="east")\n'
            "with DAG(dag_id=source.dag_id, schedule=None): pass"
        )
        self.assertTrue(report["incomplete"])
        self.assertEqual([d["dag_id"] for d in report["dags"]], ["daily"])

    def test_configured_loop_does_not_invent_a_function_id(self):
        report = self.scan(
            "from airflow.sdk import dag\n"
            "for config in read_configs():\n"
            "    if not config['enabled']: continue\n"
            "    @dag(dag_id=config['name'], schedule=config['when'])\n"
            "    def load_one(): pass\n"
            "    load_one()"
        )
        self.assertTrue(report["incomplete"])
        self.assertEqual([d["dag_id"] for d in report["dags"]], ["daily"])

    def test_ruff_preserves_coverage_warning(self):
        result = self.scan('hourly: DAG = DAG("hourly", schedule="@hourly")', ruff=True)
        self.assertIn("DAG declaration missing", result["incomplete"][0])

    def test_no_duplicate_or_unrelated_notices(self):
        for extra in (
            'from custom import Flow\nwith Flow("unrelated"): pass',
            "from airflow.sdk import DAG as Flow\nFlow = object\nother = Flow()",
            'from airflow.sdk import DAG as Flow\ndef helper(Flow):\n    with Flow("unrelated"): pass',
            'from airflow.sdk import dag\n@dag(schedule="@daily")\ndef daily_job(): pass\ndaily_job()',
            "other: DAG | None = None",
        ):
            with self.subTest(extra=extra):
                self.assertFalse(self.scan(extra)["incomplete"])

    def test_existing_dynamic_notice_is_not_repeated(self):
        report = self.scan("with DAG(dynamic_name()): pass")
        (notice,) = report["incomplete"]
        self.assertIn("verify generated DAGs separately", notice)


if __name__ == "__main__":
    unittest.main()
