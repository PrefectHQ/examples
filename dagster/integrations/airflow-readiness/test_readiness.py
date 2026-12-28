"""Run with uv run --locked python test_readiness.py."""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch

import skill

import main

SAMPLE = Path(__file__).parent / "sample"
MANUAL = 'from airflow.sdk import DAG\nwith DAG("orders", schedule=None): pass\n'


class ReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = os.environ.get("SKILLS_REPO")
        cls.modules = skill.load_skill(Path(repo) if repo else None)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def project(self, source, filename="dags.py"):
        (self.root / filename).write_text(dedent(source))
        return main.scan(self.root, *self.modules)

    def cli(self, path, *flags):
        with (
            patch.object(main, "load_skill", return_value=self.modules),
            redirect_stdout(io.StringIO()) as buf,
        ):
            status = main.main([str(path), "--json", *flags])
        return status, json.loads(buf.getvalue())

    def test_partial_autofix_and_estimates(self):
        status, report = self.cli(SAMPLE)
        self.assertEqual(status, 0)
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [3, 0])
        self.assertEqual(
            [(f["code"], f["line"]) for f in report["findings"]],
            [("datasets", 3), ("cron-date", 10)],
        )
        inventory, planner = self.modules
        expected = planner.build(inventory.build_manifest(SAMPLE, set()), None, None)[
            "dags"
        ]
        for row in report["dags"]:
            estimate = next(d for d in expected if d["dag_id"] == row["dag_id"])
            self.assertEqual(row["dagster"], {k: estimate[k] for k in row["dagster"]})
        self.assertEqual(self.cli(SAMPLE, "--fail-on-blocker"), (1, report))
        self.assertIn("orders | 3 pts", main.render(report))

    def test_removed_module_and_guarded_compatibility_import(self):
        report = self.project("import airflow.datasets.metadata as meta\n" + MANUAL)
        self.assertEqual(report["findings"][0]["severity"], "blocker")
        self.project("""
            try:
                from airflow.sdk import Asset
            except ImportError:
                from airflow.datasets import Dataset as Asset
            from airflow.sdk import DAG
            with DAG("orders", schedule=None): pass
        """)
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 0)
        self.assertEqual([f["code"] for f in report["findings"]], ["datasets-fallback"])

    def test_dagbag_shim_vs_removed_keyword(self):
        for module in (
            "airflow.models",
            "airflow.models.dagbag",
            "airflow.dag_processing.dagbag",
        ):
            with self.subTest(module=module):
                report = self.project(
                    f"from {module} import DagBag as Bag\nBag('dags', include_examples=False)\n"
                    + MANUAL
                )
                self.assertEqual(
                    [
                        h["code"]
                        for h in report["findings"]
                        if h["severity"] == "blocker"
                    ],
                    ["dagbag-examples"],
                )
                self.assertEqual(
                    len(report["findings"]), 1 if "dag_processing" in module else 2
                )

    def test_file_scopes_and_weight_per_rule(self):
        report = self.project("""
            from airflow import DAG
            from airflow.datasets import Dataset
            with DAG("daily", schedule_interval="@daily"):
                query = "{{ ds }} {{ data_interval_end }}"
                other = "{{ ts }}"
            with DAG("manual", schedule=None):
                query = "{{ ds }}"
        """)
        self.assertEqual(
            [(d["dag_id"], d["upgrade_points"]) for d in report["dags"]],
            [("daily", 5), ("manual", 3)],
        )
        self.assertEqual(
            [f["dags"] for f in report["findings"] if f["code"] == "cron-date"],
            [["daily"], ["daily"]],
        )

    def test_context_calls_and_sla_in_defaults(self):
        report = self.project("""
            from airflow.sdk import DAG, get_current_context
            defaults = {"sla": timedelta(hours=1)}
            with DAG("manual", schedule=None, default_args=defaults):
                start = get_current_context().get("execution_date")
                ds = get_current_context()["ds"]
        """)
        self.assertCountEqual(
            [f["code"] for f in report["findings"]],
            ["sla", "manual-date", "removed-context"],
        )

    def test_generated_id_requires_review(self):
        report = self.project("""
            from airflow.sdk import DAG
            for region in regions:
                with DAG(f"sales_{region}", schedule=None):
                    pass
        """)
        self.assertTrue(report["incomplete"])
        self.assertEqual(report["dags"], [])

    def test_metadata_access_vs_application_queries(self):
        report = self.project("""
            from airflow.sdk import DAG, task
            from airflow.models.dagrun import DagRun as Run
            from airflow.utils.session import create_session
            from airflow import settings
            with DAG("audit", schedule=None):
                @task
                def audit(session):
                    with create_session() as s:
                        s.query(Run).count()
                    settings.Session()
                    session.query(Customer).count()
        """)
        hits = [f["line"] for f in report["findings"] if f["code"] == "metadata-db"]
        self.assertEqual(hits, [9, 10, 11])
        self.assertEqual(report["dags"][0]["upgrade_points"], 1)

    def test_runtime_risks_and_separate_sql_client(self):
        (self.root / "report.sql").write_text(
            "SELECT\n'{{ prev_ds }}', '{{ next_ds }}'"
        )
        (self.root / "client.py").write_text(
            "BASE = '/api/v1'\nRUNS = '/dags/x/dagRuns'"
        )
        report = self.project("""
            from airflow import DAG
            with DAG("alerts", sla_miss_callback=alert):
                day = context["execution_date"]
        """)
        self.assertCountEqual(
            [f["code"] for f in report["findings"]],
            [
                "missing-schedule",
                "removed-context",
                "removed-context",
                "rest-v1",
                "sla",
            ],
        )
        self.assertEqual(report["dags"][0]["upgrade_points"], 3)
        self.assertEqual(report["findings"][-1]["line"], 2)
        self.assertEqual(report["findings"][-1]["dags"], [])

    def test_clean_sources_never_execute(self):
        marker = self.root / "executed"
        report = self.project(f"""
            from airflow.sdk import DAG, Asset
            from pathlib import Path
            Path({str(marker)!r}).touch()
            # from airflow.datasets import Dataset
            ds = "unrelated"
            url = "https://example.com/api/v1/orders"
            with DAG("pinned", schedule=CronDataIntervalTimetable("@daily", timezone="UTC")):
                query = "{{{{ ds }}}}"
            with DAG("manual", schedule=None):
                query = '{{{{ params.ds }}}} {{{{ params["execution_date"] }}}}'
        """)
        self.assertFalse(marker.exists())
        self.assertEqual(len(report["dags"]), 2)
        self.assertEqual(report["findings"], [])
        self.assertNotIn(str(self.root), json.dumps(report))

    def test_yaml_gets_estimate_without_python_score(self):
        report = self.project(
            """
            daily:
              tasks:
                hello:
                  operator: airflow.operators.bash.BashOperator
        """,
            "factory.yml",
        )
        self.assertIsNone(report["dags"][0]["upgrade_points"])
        self.assertEqual(report["dags"][0]["dagster"]["tasks"], 1)

    def test_incomplete_scans_are_not_clean(self):
        self.assertEqual(self.cli(self.root)[0], 2)
        self.project(MANUAL)
        self.project("from airflow import (", "broken.py")
        self.assertEqual(self.cli(self.root)[0], 2)
        report = self.project(MANUAL, "another.py")
        self.assertFalse(report["dags"])
        self.assertIn("Duplicate DAG ID", " ".join(report["incomplete"]))

    def test_skip_virtual_environment_and_reject_link(self):
        env = self.root / ".venv"
        env.mkdir()
        (env / "bad.py").write_text("from airflow import (")
        self.assertFalse(self.project(MANUAL)["incomplete"])
        (self.root / "link.py").symlink_to(env / "bad.py")
        with self.assertRaisesRegex(ValueError, "links"):
            main.scan(self.root, *self.modules)

    def test_mismatched_script_is_never_loaded(self):
        with (
            patch.object(skill, "_git", return_value=b"untrusted"),
            patch.object(skill, "_load") as load,
        ):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                skill.load_skill(self.root)
            load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
