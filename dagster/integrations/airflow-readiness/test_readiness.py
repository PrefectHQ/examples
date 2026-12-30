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

    def test_removed_operator_patterns_affect_exit_and_scores(self):
        self.project("""
            from airflow.sdk import DAG
            from airflow.operators.subdag import SubDagOperator
            from airflow.operators.python import PythonOperator
            with DAG("first", schedule=None):
                PythonOperator(provide_context=True)
            with DAG("second", schedule=None):
                pass
        """)
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 1)
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [4, 2])
        self.assertEqual(
            [(h["code"], h["dags"]) for h in report["findings"]],
            [("subdag-import", ["first", "second"]), ("provide-context", ["first"])],
        )

    def test_cron_reads_day_in_imported_task(self):
        tasks = self.root / "nested/dags/lib"
        tasks.mkdir(parents=True)
        (tasks / "reports.py").write_text(
            dedent("""\
            from airflow.decorators import task as job
            @job()
            def daily(**context):
                return context["data_interval_start"].date()
            @job
            def weekly(**context):
                return context["data_interval_start"]
            @job
            def unused(**kwargs):
                return kwargs["data_interval_start"].date()
        """)
        )
        self.project(
            """
            from airflow import DAG
            from lib.reports import daily as report, weekly
            with DAG("daily", schedule="0 2 * * *"):
                report()
                report()
                weekly()
            with DAG("manual", schedule=None):
                report()
        """,
            "nested/dags/workflow.py",
        )
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 0)
        (hit,) = report["findings"]
        self.assertEqual((hit["code"], hit["severity"]), ("report-day", "review"))
        self.assertEqual((hit["file"], hit["line"]), ("nested/dags/lib/reports.py", 4))
        self.assertEqual(hit["dags"], ["daily"])
        self.assertEqual([row["upgrade_points"] for row in report["dags"]], [1, 0])

    def test_imported_day_respects_corrected_and_unrelated_code(self):
        source = """
            from airflow.sdk import DAG
            import helpers as h
            with DAG("daily", schedule="@daily"):
                h.report()
        """
        for body in (
            'return context["data_interval_end"].subtract(days=1).date()',
            'return params["data_interval_start"].date()',
            'return context["data_interval_start"]',
        ):
            with self.subTest(body=body):
                self.project(
                    f"""
                    from airflow.sdk import task
                    @task
                    def report(**context):
                        {body}
                """,
                    "helpers.py",
                )
                report = self.project(source)
                self.assertEqual(report["findings"], [])
        self.project(
            """
            from airflow.sdk import task
            @task
            def report(data_interval_start=None):
                return data_interval_start.strftime("%F")
        """,
            "helpers.py",
        )
        self.assertEqual(self.project(source)["findings"][0]["code"], "report-day")
        for schedule in ("None", "CronDataIntervalTimetable('0 2 * * *')"):
            report = self.project(source.replace('"@daily"', schedule))
            self.assertEqual(report["findings"], [])

    def test_ambiguous_imports_or_unrelated_helpers_do_not_get_day_reviews(self):
        source = """
            from airflow.sdk import DAG
            from helpers import report
            with DAG("daily", schedule="@daily"):
                report()
        """
        (self.root / "dags").mkdir()
        helper = """
            from airflow.sdk import task
            @task
            def report(**ctx):
                return ctx.get("data_interval_start").date()
        """
        self.project(helper.replace("airflow.sdk", "app"), "helpers.py")
        self.assertFalse(self.project(source, "dags/work.py")["findings"])
        self.project(helper, "helpers.py")
        self.assertEqual(len(self.project(source, "dags/work.py")["findings"]), 1)
        self.project(helper, "dags/helpers.py")
        self.assertFalse(self.project(source, "dags/work.py")["findings"])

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

    def test_dagster_migration_report_matches_readme_and_preserves_json(self):
        status, report = self.cli(SAMPLE)
        self.assertEqual(status, 0)
        before = json.dumps(report, sort_keys=True)
        text = main.render(report)
        self.assertTrue(
            text.startswith("Dagster migration and Airflow 3 readiness checker")
        )
        self.assertIn("DAG | Airflow 3 risk points | Dagster migration estimate", text)
        self.assertIn("Pilot one DAG marked for native migration", text)
        self.assertIn("Dagster asset partition", text)
        self.assertNotIn("blocking Dagster asset check", text)
        self.assertNotIn("Airlift", text)
        self.assertIn(
            f"/tree/{report['skill_revision']}/plugins/dagster/skills/migrating-airflow-to-dagster",
            text,
        )
        self.assertEqual(json.dumps(report, sort_keys=True), before)
        readme = Path(__file__).with_name("README.md").read_text()
        excerpt = readme.split("```text\n", 1)[1].split("\n```", 1)[0]
        for part in excerpt.split("\n...\n"):
            self.assertIn(part, text)

    def test_dagster_guidance_depends_on_route_and_window_risk(self):
        _, report = self.cli(SAMPLE)
        report["findings"] = [
            {"file": "query.sql", **main.finding(1, "empty-window", ["orders"])}
        ]
        report["dags"][0]["dagster"].update(
            path="observe/bridge with airlift", route="n/a"
        )
        report["dags"][1]["dagster"].update(path="defer", route="n/a")
        text = main.render(report)
        self.assertIn("0 native | 1 observe or bridge | 1 deferred", text)
        self.assertIn("Airlift compatibility", text)
        self.assertIn("Leave deferred DAGs in Airflow", text)
        self.assertIn("blocking Dagster asset check", text)
        self.assertNotIn("Pilot one DAG marked for native migration", text)
        self.assertNotIn("Dagster asset partition", text)

    def test_partial_inventory_takes_priority_over_migration_pilot(self):
        _, report = self.cli(SAMPLE)
        for key, value in (
            ("incomplete", ["Unresolved DAG ID"]),
            ("factory_calls", [{"dag_id": None}]),
            ("dags", []),
        ):
            with self.subTest(key=key):
                text = "\n".join(main.dagster_steps({**report, key: value}))
                self.assertIn("Reconcile this list", text)
                self.assertNotIn("Pilot one DAG marked for native migration", text)
        report["findings"] = [
            {"file": "factory.py", **main.finding(2, "restart-window", [])}
        ]
        text = main.render(report)
        self.assertIn("Identify which DAGs use the unassigned code", text)
        self.assertIn("first Dagster batch after restart", text)
        self.assertNotIn("Pilot one DAG marked for native migration", text)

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

    def test_removed_mapped_module_and_aliases(self):
        for statement in (
            "import airflow.models.mappedoperator",
            "import airflow.models.mappedoperator as mapped",
            "from airflow.models import mappedoperator as mapped",
            "from airflow.models.mappedoperator import OperatorPartial as Partial",
            "from airflow.models.mappedoperator import MappedOperator, OperatorPartial",
        ):
            with self.subTest(statement=statement):
                self.project(statement + "\n" + MANUAL)
                status, report = self.cli(self.root, "--fail-on-blocker")
                self.assertEqual(status, 1)
                (hit,) = report["findings"]
                self.assertEqual(
                    (hit["code"], hit["line"]), ("mappedoperator-import", 1)
                )
                self.assertEqual(
                    (hit["severity"], hit["dags"]), ("blocker", ["orders"])
                )
                self.assertIn(
                    "airflow.sdk.definitions.mappedoperator", main.render(report)
                )

    def test_root_dataset_import_left_beside_asset_still_blocks_loading(self):
        report = self.project("""
            from airflow import (
                Dataset as LegacyDataset,
            )
            from airflow.sdk import DAG, Asset
            with DAG("orders", schedule=None): pass
            with DAG("sales", schedule=None): pass
        """)
        (hit,) = report["findings"]
        self.assertEqual((hit["code"], hit["line"]), ("dataset-root", 3))
        self.assertEqual(hit["dags"], ["orders", "sales"])
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [2, 2])
        self.assertIn("airflow.sdk.Asset", hit["action"])
        self.assertEqual(self.cli(self.root, "--fail-on-blocker")[0], 1)

    def test_import_fallbacks_and_deferred_imports_need_review(self):
        self.project("""
            from airflow.sdk import DAG
            try:
                from airflow.sdk import Asset
            except ImportError:
                from airflow import Dataset as Asset
            try:
                from airflow.models.mappedoperator import MappedOperator
            except (ImportError, ModuleNotFoundError):
                from airflow.sdk.definitions.mappedoperator import MappedOperator
            def legacy_plugin():
                import airflow.models.mappedoperator
            if TYPE_CHECKING:
                from airflow.models.mappedoperator import OperatorPartial
            with DAG("orders", schedule=None): pass
        """)
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 0)
        self.assertEqual(
            [(h["line"], h["code"]) for h in report["findings"]],
            [
                (6, "dataset-root-review"),
                (8, "mappedoperator-review"),
                (12, "mappedoperator-review"),
                (14, "mappedoperator-review"),
            ],
        )
        self.assertTrue(all(h["severity"] == "review" for h in report["findings"]))

    def test_invalid_sdk_paths_in_generated_upgrades(self):
        for module, symbol in (
            ("airflow.dag", "DAG"),
            ("airflow.operators.dag", "DAG"),
            ("airflow.task", "task"),
            ("airflow.decorators", "task_decorator"),
            ("airflow.decorators", "taskflow"),
            ("airflow.decorators.task", "task"),
            ("airflow.decorators.python", "task"),
        ):
            with self.subTest(module=module, symbol=symbol):
                header = f"from {module} import {symbol} as legacy\n"
                report = self.project(
                    header + MANUAL + 'with DAG("second", schedule=None): pass\n'
                )
                (hit,) = report["findings"]
                self.assertEqual(
                    (hit["code"], hit["severity"], hit["line"]),
                    ("invalid-sdk-import", "blocker", 1),
                )
                self.assertEqual(hit["dags"], ["orders", "second"])
                self.assertIn("airflow.sdk", hit["action"])

    def test_invalid_sdk_paths_respect_conditional_and_relative_imports(self):
        self.project("""
            from airflow.sdk import DAG, task
            from airflow.models.dag import DAG as Classic
            from airflow.decorators import task as decorate
            from .airflow.dag import DAG as Local
            try:
                from airflow.operators.dag import DAG as Old
            except ImportError:
                Old = DAG
            def helper():
                from airflow.decorators import task_decorator
            with DAG("orders", schedule=None): pass
        """)
        status, report = self.cli(self.root, "--fail-on-blocker", "--ruff")
        self.assertEqual(status, 0)
        self.assertEqual(
            [
                (h["line"], h["severity"])
                for h in report["findings"]
                if h["code"] == "invalid-sdk-review"
            ],
            [(7, "review"), (11, "review")],
        )
        self.assertFalse(
            any(h["code"] == "invalid-sdk-import" for h in report["findings"])
        )

    def test_valid_imports_and_lookalikes_stay_clean(self):
        report = self.project("""
            from airflow.sdk import DAG, Asset
            from airflow.sdk.definitions.mappedoperator import MappedOperator, OperatorPartial
            from airflow.models import MappedOperator as Mapped
            from airflow.utils.dates import cron_presets
            from .airflow import Dataset
            from .airflow.models.mappedoperator import MappedOperator
            from airflow.models.mappedoperator_utils import something
            from other import Dataset
            # import airflow.models.mappedoperator
            text = "from airflow import Dataset"
            hourly = cron_presets["@hourly"]
            with DAG("orders", schedule=None): pass
        """)
        self.assertEqual(report["findings"], [])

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

    def test_external_marker_keyword_before_and_after_import_migration(self):
        for module in (
            "airflow.sensors.external_task",
            "airflow.providers.standard.sensors.external_task",
        ):
            for statement, target in (
                (f"from {module} import ExternalTaskMarker", "ExternalTaskMarker"),
                (f"from {module} import ExternalTaskMarker as Mark", "Mark"),
                (f"import {module} as tasks", "tasks.ExternalTaskMarker"),
                (f"import {module}", f"{module}.ExternalTaskMarker"),
            ):
                with self.subTest(statement=statement):
                    self.project(f"""
                        from airflow.sdk import DAG
                        {statement}
                        with DAG("orders", schedule=None):
                            {target}(
                                execution_date=when,
                            )
                            {target}(execution_date=other)
                        with DAG("sales", schedule=None):
                            {target}(logical_date=when)
                    """)
                    status, report = self.cli(self.root, "--fail-on-blocker")
                    self.assertEqual(status, 1)
                    self.assertEqual(
                        [(h["code"], h["line"], h["dags"]) for h in report["findings"]],
                        [("marker-execution-date", n, ["orders"]) for n in (6, 8)],
                    )
                    self.assertEqual(
                        [d["upgrade_points"] for d in report["dags"]], [2, 0]
                    )
                    self.assertIn("logical_date", main.render(report))

    def test_marker_keyword_and_template_are_independent(self):
        report = self.project("""
            from airflow.sdk import DAG
            from airflow.providers.standard.sensors.external_task import ExternalTaskMarker
            with DAG("daily", schedule="0 0 * * *"):
                ExternalTaskMarker(execution_date="{{ logical_date.isoformat() }}")
                ExternalTaskMarker(logical_date="{{ execution_date }}")
        """)
        self.assertEqual(
            [(h["line"], h["code"]) for h in report["findings"]],
            [(5, "cron-date"), (5, "marker-execution-date"), (6, "removed-context")],
        )

    def test_marker_requires_an_unambiguous_airflow_import(self):
        report = self.project("""
            from airflow.sensors.external_task import ExternalTaskMarker as Mark
            from airflow.sensors.external_task import ExternalTaskSensor
            from .airflow.sensors.external_task import ExternalTaskMarker as Relative
            Mark(execution_date=when)
            def wrapper(Mark):
                Mark(execution_date=when)
            def replacement():
                Mark = custom
                Mark(execution_date=when)
            def local():
                from airflow.sensors.external_task import ExternalTaskMarker
                ExternalTaskMarker(execution_date=when)
            def other():
                ExternalTaskMarker(execution_date=when)
            Relative(execution_date=when)
            something.ExternalTaskMarker(execution_date=when)
            ExternalTaskSensor(execution_date_fn=lookup)
            TriggerDagRunOperator(execution_date=when)
            XCom.get_many(execution_date=when)
            text = "Mark(execution_date=when)"
        """)
        self.assertEqual(
            [(h["line"], h["code"]) for h in report["findings"]],
            [(5, "marker-execution-date"), (13, "marker-execution-date")],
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

    def test_schedule_in_unpacked_options_keeps_date_checks(self):
        report = self.project("""
            from airflow.sdk import DAG, dag
            shared = {"schedule": "*/15 * * * *", "start_date": make_date()}
            for env in environments:
                @dag(dag_id=f"check_{env}", **shared)
                def check():
                    query = "{{ ds }}"
            manual: dict = {"schedule": None, "on_failure_callback": alert}
            with DAG("manual", **manual):
                query = "{{ ds }}"
            once = DAG("once", **{"schedule": "@once"})
        """)
        self.assertEqual(
            [(h["code"], h["dags"]) for h in report["findings"]],
            [("cron-date", []), ("manual-date", ["manual"])],
        )
        self.assertTrue(report["incomplete"])
        self.assertCountEqual([d["dag_id"] for d in report["dags"]], ["manual", "once"])

    def test_generated_durations_request_a_restart_check_without_claiming_ids(self):
        (self.root / "batch_config.py").write_text(
            'STREAMS = [("drift", 73, True), ("station", 115, False)]\n'
        )
        source = dedent("""\
            from datetime import timedelta as span
            from airflow import DAG
            from batch_config import STREAMS
            def bounds(**ctx):
                return ctx["data_interval_start"], ctx["data_interval_end"]
            for stream, minutes, backlog in STREAMS:
                options = {
                    "schedule_interval": span(minutes=minutes),
                    "catchup": backlog,
                }
                with DAG("batch_" + stream, **options) as job:
                    pass
            with DAG("manual", schedule=None): pass
        """)
        for key in ("schedule_interval", "schedule"):
            with self.subTest(key=key):
                code = source.replace("schedule_interval", key)
                report = self.project(code)
                (hit,) = report["findings"]
                self.assertEqual((hit["code"], hit["line"]), ("restart-window", 8))
                self.assertEqual(hit["severity"], "review")
                self.assertEqual(hit["dags"], [])
                self.assertIn("catchup=False", hit["action"])
                self.assertIn("data_interval_start", hit["action"])
                self.assertIn("data_interval_end", hit["action"])
                self.assertTrue(report["incomplete"])
                (neighbor,) = report["dags"]
                self.assertEqual(neighbor["upgrade_points"], 0)
                self.assertEqual((self.root / "dags.py").read_text(), code)

    def test_restart_review_requires_an_unambiguous_duration_and_policy(self):
        source = dedent("""\
            import datetime as dt
            from airflow.models import DAG as Flow
            for name in names:
                opts = {"schedule": dt.timedelta(minutes=17), "catchup": False}
                with Flow(name, **opts): pass
        """)

        def reviews(code):
            return [
                h
                for h in self.project(code)["findings"]
                if h["code"] == "restart-window"
            ]

        self.assertEqual(len(reviews(source)), 1)
        for code in (
            source.replace("False", "True"),
            source.replace("False", "read_policy()"),
            source.replace("dt.timedelta(minutes=17)", '"@hourly"'),
            source.replace(
                "dt.timedelta(minutes=17)", "Explicit(dt.timedelta(minutes=17))"
            ),
            source.replace("False}", "False, **overrides}"),
            source.replace("False}", 'False, "catchup": True}'),
            source.replace("with Flow", "opts.update(settings)\n    with Flow"),
            source.replace("Flow(name,", "Flow(update(opts),"),
            source.replace("datetime as dt", "custom as dt"),
            source.replace("airflow.models", "custom"),
        ):
            with self.subTest(code=code):
                self.assertFalse(reviews(code))

    def test_duration_in_shared_options_points_to_one_line_for_both_dags(self):
        self.project("""\
            from datetime import timedelta
            from airflow.sdk import DAG
            OPTIONS = {
                "schedule": timedelta(minutes=45),
                "catchup": True,
            }
            for region in ("east", "west"):
                with DAG(dag_id=f"ingest_{region}", **OPTIONS): pass
            with DAG("manual", schedule=None): pass
        """)
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 0)
        (hit,) = report["findings"]
        self.assertEqual((hit["code"], hit["line"]), ("delta-schedule", 4))
        self.assertEqual(hit["severity"], "review")
        self.assertEqual(hit["dags"], ["ingest_east", "ingest_west"])
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [1, 1, 0])
        self.assertIn("first run", hit["action"])
        self.assertIn("DeltaDataIntervalTimetable", hit["action"])

    def test_delta_snapshot_review_survives_ruff_without_changing_source(self):
        source = dedent("""\
            from datetime import timedelta
            from airflow.sdk import DAG, task
            @task
            def snapshot(**kwargs):
                return kwargs["data_interval_start"].strftime("stock/%Y%m%d")
            with DAG("inventory", schedule=timedelta(days=1), catchup=False):
                snapshot()
        """)
        self.project(source)
        status, report = self.cli(self.root, "--fix", "--fail-on-blocker")
        self.assertEqual(status, 0)
        self.assertEqual((self.root / "dags.py").read_text(), source)
        (hit,) = report["findings"]
        self.assertEqual((hit["code"], hit["line"]), ("delta-schedule", 6))
        self.assertEqual(hit["source"], "checker")
        self.assertEqual(hit["dags"], ["inventory"])
        self.assertIn("data_interval_start", hit["action"])

    def test_duration_aliases_and_named_constants(self):
        report = self.project("""\
            import datetime as dt
            from datetime import timedelta as span
            from dateutil.relativedelta import relativedelta
            from airflow.sdk import DAG, dag
            PERIOD = dt.timedelta(hours=2)
            a = DAG("two_hour", schedule=PERIOD)
            @dag(schedule=span(minutes=15))
            def quarter_hour(): pass
            with DAG("monthly", **{"schedule": relativedelta(months=1)}): pass
        """)
        self.assertEqual(
            [
                (h["line"], h["dags"])
                for h in report["findings"]
                if h["code"] == "delta-schedule"
            ],
            [(6, ["two_hour"]), (7, ["quarter_hour"]), (9, ["monthly"])],
        )

    def test_explicit_timetable_or_non_schedule_duration_stays_quiet(self):
        report = self.project("""
            from datetime import timedelta
            from airflow.sdk import DAG, DeltaDataIntervalTimetable, DeltaTriggerTimetable
            from custom import timedelta as other
            every = timedelta(days=1)
            every = custom()
            with DAG("runtime", schedule=every): pass
            with DAG("interval", schedule=DeltaDataIntervalTimetable(timedelta(days=1))): pass
            with DAG("trigger", schedule=DeltaTriggerTimetable(timedelta(minutes=5))): pass
            with DAG("custom", schedule=other()): pass
            with DAG("manual", schedule=None, dagrun_timeout=timedelta(hours=1)): pass
            with DAG("override", **{"schedule": timedelta(days=2), "schedule": None}): pass
            with DAG("legacy", schedule_interval=timedelta(minutes=5)): pass
        """)
        self.assertEqual([h["code"] for h in report["findings"]], ["schedule-interval"])

    def test_unresolved_dag_id_leaves_duration_finding_unscored(self):
        report = self.project("""\
            from datetime import timedelta
            from airflow.models import DAG
            dag = DAG(dag_id=runtime_id(), schedule=timedelta(seconds=32))
            with DAG("manual", schedule=None): pass
        """)
        self.assertTrue(report["incomplete"])
        (hit,) = report["findings"]
        self.assertEqual(
            (hit["code"], hit["line"], hit["dags"]), ("delta-schedule", 3, [])
        )
        self.assertEqual(report["dags"][0]["upgrade_points"], 0)
        self.assertIn("Outside DAG scores: 0 blockers, 1 review", main.render(report))

    def test_duration_review_follows_airflow_alias_and_compatible_imports(self):
        report = self.project("""\
            from datetime import timedelta
            try:
                from airflow.sdk import DAG
            except ImportError:
                from airflow import DAG
            from airflow.sdk import DAG as Workflow
            with DAG("named", schedule=timedelta(minutes=15)): pass
            with Workflow("alias", schedule=timedelta(hours=1)): pass
        """)
        self.assertEqual(
            [
                (h["line"], h["dags"])
                for h in report["findings"]
                if h["code"] == "delta-schedule"
            ],
            [(7, ["named"]), (8, [])],
        )

    def test_ignore_unrelated_constructor_or_shadowed_duration(self):
        for source in (
            "from custom import DAG\nfrom datetime import timedelta",
            "from airflow import DAG\nfrom datetime import timedelta\ntimedelta = custom",
            "from airflow import DAG\nfrom custom import timedelta",
            "from airflow import DAG\nfrom custom import DAG\nfrom datetime import timedelta",
        ):
            with self.subTest(source=source):
                report = self.project(
                    source + '\nwith DAG("foo", schedule=timedelta(days=1)): pass\n'
                )
                self.assertFalse(report["findings"])

    def test_shared_legacy_key_is_reported_at_source_with_owners(self):
        self.project("""
            from airflow import DAG
            opts = {
                "schedule_interval": None,
                "start_date": get_start(),
            }
            with DAG("first", **opts): pass
            second = DAG("second", **opts)
            with DAG("safe", schedule=None): pass
        """)
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 1)
        self.assertEqual(len(report["findings"]), 1)
        hit = report["findings"][0]
        self.assertEqual(hit["dags"], ["first", "second"])
        self.assertEqual((hit["code"], hit["line"]), ("schedule-interval", 4))
        self.assertIn("dags.py:4 [blocker/schedule-interval]", main.render(report))
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [2, 2, 0])

    def test_uncertain_options_are_never_treated_as_omissions(self):
        for setup in (
            "from config import opts",
            "opts = make_options()",
            "opts = {key: None}",
            "opts = {**defaults}",
            "opts = {}\nopts.update(extra)",
            "opts = {'schedule_interval': None}\nopts.pop('schedule_interval')",
            "opts = {}\nopts['schedule'] = None",
            "opts = {}\nif flag: opts = defaults",
            "opts = {}\nalias = opts\nalias.clear()",
        ):
            with self.subTest(setup=setup):
                report = self.project(
                    f'from airflow import DAG\n{setup}\nwith DAG("x", **opts): pass\n'
                )
                self.assertEqual(
                    [(h["severity"], h["code"]) for h in report["findings"]],
                    [("review", "unknown-schedule")],
                )

    def test_unpacked_schedule_controls(self):
        report = self.project("""
            from airflow.sdk import DAG
            opts = {"schedule_interval": None}
            unrelated(**opts)
            with DAG("omitted", default_args={"schedule": None}, **{"catchup": False}): pass
            with DAG("direct", schedule=None, **dynamic()): pass
            with DAG("legacy", schedule_interval=None, **dynamic()): pass
            with DAG("both", schedule=None, **opts): pass
        """)
        self.assertCountEqual(
            [(h["code"], h["dags"]) for h in report["findings"]],
            [
                ("missing-schedule", ["omitted"]),
                ("schedule-interval", ["legacy"]),
                ("schedule-interval", ["both"]),
            ],
        )

    def test_schedule_overrides_follow_dictionary_order(self):
        report = self.project("""
            from airflow.sdk import DAG
            repeated = {"schedule": None, "schedule": "@daily"}
            with DAG("daily", **repeated):
                query = "{{ ds }}"
            with DAG("uncertain", **{"schedule": None, **overrides}):
                query = "{{ ds }}"
            with DAG("manual", **{**overrides, "schedule": None}):
                query = "{{ ds }}"
            with DAG("legacy", **{"schedule_interval": None, **overrides}):
                query = "{{ ds }}"
        """)
        self.assertCountEqual(
            [(h["code"], h["dags"]) for h in report["findings"]],
            [
                ("cron-date", ["daily"]),
                ("unknown-schedule", ["uncertain"]),
                ("manual-date", ["manual"]),
                ("schedule-interval", ["legacy"]),
            ],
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

    def test_summary_counts_shared_helper_once_without_inventing_owners(self):
        self.project("""
            from airflow.sdk import DAG
            from helper import source
            with DAG("orders", schedule=None): pass
            with DAG("refunds", schedule=None): pass
        """)
        self.project(
            "from airflow import Dataset\nsource = Dataset('s3://a')", "helper.py"
        )
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 1)
        self.assertEqual(report["findings"][0]["dags"], [])
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [0, 0])
        text = main.render(report)
        self.assertIn("1 blocker, 0 reviews", text)
        self.assertIn("Outside DAG scores: 1 blocker, 0 reviews", text)
        self.assertLess(text.index("helper.py:1"), text.index("orders |"))
        self.assertEqual(text.count("helper.py:1"), 1)

    def test_gusty_factory_warns_even_when_static_dags_are_present(self):
        self.project(MANUAL)
        self.project(
            """
            from gusty import create_dag as generate
            for folder in folders:
                globals()[folder] = generate(folder)
        """,
            "factory.py",
        )
        for helper, expected in [
            ("pass", "0 blockers"),
            ("from airflow import Dataset", "1 blocker"),
        ]:
            self.project(helper, "helper.py")
            status, report = self.cli(self.root, "--fail-on-blocker")
            self.assertEqual(status, 2)
            self.assertIn("factory.py:4", report["incomplete"][0])
            text = main.render(report)
            self.assertIn("Partial inventory", text)
            self.assertIn(expected, text)
            self.assertLess(text.index("Gusty"), text.index("orders |"))
        self.project("from gusty import create_dag\n", "factory.py")
        self.assertFalse(self.project("create_dag(folder)", "other.py")["incomplete"])
        self.assertTrue(
            self.project("import gusty as g\ng.create_dags(root)")["incomplete"]
        )

    def test_unassigned_review_exit_and_clean_scan_caveat(self):
        self.project(MANUAL)
        report = self.project("SELECT '{{ execution_date }}'", "helper.sql")
        self.assertEqual(self.cli(self.root, "--fail-on-blocker")[0], 0)
        self.assertIn("Outside DAG scores: 0 blockers, 1 review", main.render(report))
        clean = self.project("SELECT 1", "helper.sql")
        self.assertIn("No inventory warnings", main.render(clean))
        self.assertIn("Verify with real runs", main.render(clean))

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

    def test_request_window_in_factory_config_is_an_unscored_review(self):
        source = """
            from airflow.sdk import dag
            configs = [
                ExtractConfig(
                    dag_id="roads", schedule="@daily", endpoint="/roads",
                    templated_params={
                        "startDate": "{{ data_interval_start.isoformat() }}",
                        "endDate": "{{ data_interval_end.isoformat() }}",
                    },
                )
            ]
        """
        result = self.project(source)
        (hit,) = result["findings"]
        self.assertEqual(
            (hit["code"], hit["severity"], hit["line"]), ("request-window", "review", 7)
        )
        self.assertEqual(hit["dags"], [])
        plain = (
            source.replace("templated_params", "query_params")
            .replace("startDate", "from")
            .replace("endDate", "to")
            .replace(".isoformat()", "")
        )
        self.assertEqual(self.project(plain)["findings"], [hit])
        for other in (
            source.replace('"@daily"', "None"),
            source.replace('"@daily"', "CronDataIntervalTimetable('@daily')"),
            source.replace("data_interval_start", "data_interval_end.subtract(days=1)"),
            source.replace('"endDate"', '"deadline"'),
            source.replace("data_interval_end.isoformat()", "data_interval_end"),
            source.replace("data_interval_end", "data_interval_ end"),
            source.replace("from airflow.sdk", "from unrelated"),
            source.replace("templated_params={", "templated_params={**other,"),
        ):
            with self.subTest(other=other):
                self.assertFalse(self.project(other)["findings"])

    def test_ruff_scan_is_optional_read_only_and_preserves_distinct_arguments(self):
        path = self.root / "dags.py"
        self.project("""
            from airflow.sdk import DAG
            with DAG("orders", schedule_interval="@daily", default_view="grid"):
                pass
        """)
        original = path.read_bytes()
        (self.root / "ruff.toml").write_text('fix = true\\nignore = ["AIR301"]')
        status, report = self.cli(self.root, "--ruff", "--fail-on-blocker")
        self.assertEqual(status, 1)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((self.root / ".ruff_cache").exists())
        self.assertEqual(report["ruff"]["files_changed"], [])
        hits = {h["code"]: h for h in report["findings"]}
        self.assertEqual(len(report["findings"]), 2)
        self.assertEqual(hits["schedule-interval"]["source"], "both")
        self.assertEqual(hits["schedule-interval"]["ruff"], ["AIR301"])
        self.assertEqual(hits["AIR301"]["source"], "ruff")
        self.assertIn("default_view", hits["AIR301"]["action"])
        self.assertEqual(report["dags"][0]["upgrade_points"], 4)
        self.assertIn("schedule-interval + Ruff AIR301", main.render(report))
        _, plain = self.cli(self.root)
        self.assertNotIn("ruff", plain)
        self.assertEqual([h["code"] for h in plain["findings"]], ["schedule-interval"])

    def test_ruff_fixes_rescan_and_only_remove_obsolete_imports(self):
        path = self.root / "dags.py"
        self.project("""
            from airflow.sdk import DAG
            from airflow.operators.dummy import DummyOperator
            from airflow.utils.dates import days_ago as old
            from airflow import (
                Dataset,
                settings,
            )
            import sys
            with DAG("orders", schedule_interval="@daily"):
                DummyOperator(task_id="export")
        """)
        _, before = self.cli(self.root, "--ruff")
        imports = [h for h in before["findings"] if "F401" in h["ruff"]]
        self.assertEqual(len(imports), 2)
        self.assertEqual({h["source"] for h in imports}, {"both", "ruff"})
        self.assertEqual(sum(h["code"] == "dataset-root" for h in imports), 1)
        status, report = self.cli(self.root, "--fix", "--fail-on-blocker")
        self.assertEqual(status, 0)
        self.assertEqual(report["ruff"]["files_changed"], ["dags.py"])
        self.assertIn("Ruff edited: dags.py", main.render(report))
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["dags"][0]["upgrade_points"], 0)
        edited = path.read_text()
        for token in ("DummyOperator", "Dataset", "days_ago", "schedule_interval"):
            self.assertNotIn(token, edited)
        for token in ("settings", "import sys", "EmptyOperator", "schedule="):
            self.assertIn(token, edited)
        _, again = self.cli(self.root, "--fix")
        self.assertEqual(again["ruff"]["files_changed"], [])
        self.assertEqual(edited, path.read_text())

    def test_ruff_does_not_remove_relative_imports_or_guarded_names(self):
        self.project("""
            from .plugins import register
            from airflow.utils.dates import days_ago
            from airflow.sdk import DAG
            if old_version:
                from airflow.operators.dummy import DummyOperator
            with DAG("orders", schedule=None):
                pass
        """)
        _, result = self.cli(self.root, "--fix")
        source = (self.root / "dags.py").read_text()
        self.assertIn("from .plugins import register", source)
        self.assertIn("from airflow.operators.dummy import DummyOperator", source)
        self.assertFalse(any("register" in h["action"] for h in result["findings"]))
        guarded = next(h for h in result["findings"] if "DummyOperator" in h["action"])
        self.assertEqual(guarded["severity"], "review")

    def test_ruff_leaves_indirect_schedule_and_unsafe_moves_for_review(self):
        self.project("""
            from airflow import DAG
            options = {"schedule_interval": "@daily"}
            with DAG("orders", **options):
                pass
        """)
        status, report = self.cli(self.root, "--fix", "--fail-on-blocker")
        self.assertEqual(status, 1)
        self.assertFalse(report["ruff"]["files_changed"])
        hits = {h["code"]: h for h in report["findings"]}
        self.assertEqual(hits["schedule-interval"]["source"], "checker")
        self.assertEqual(hits["AIR311"]["severity"], "review")

    def test_ruff_incomplete_and_skipped_inputs(self):
        self.project(MANUAL)
        self.project("from airflow import (", "broken.py")
        ignored = self.root / ".venv"
        ignored.mkdir()
        old = "from airflow.utils.dates import days_ago"
        (ignored / "ignored.py").write_text(old)
        status, report = self.cli(self.root, "--fix")
        self.assertEqual(status, 2)
        self.assertEqual(report["ruff"]["files_checked"], 2)
        self.assertEqual((ignored / "ignored.py").read_text(), old)
        self.assertFalse(report["ruff"]["files_changed"])

    def test_ruff_preserves_reexports_and_explicit_suppressions(self):
        self.project(MANUAL)
        old = "from airflow.utils.dates import days_ago"
        (self.root / "__init__.py").write_text(old)
        (self.root / "ignored.py").write_text(old + "  # noqa: F401")
        _, report = self.cli(self.root, "--fix")
        self.assertFalse(report["ruff"]["files_changed"])
        self.assertNotIn("ignored.py", [h["file"] for h in report["findings"]])

    def test_ruff_combines_matching_rules_but_preserves_other_warnings(self):
        self.project("""
            from airflow.sdk import DAG
            from airflow.operators.python import PythonOperator as Op
            with DAG("first", schedule=None):
                Op(task_id="abc", provide_context=True)
            with DAG("second", schedule=None):
                pass
        """)
        _, report = self.cli(self.root, "--ruff")
        hits = report["findings"]
        self.assertCountEqual([h["code"] for h in hits], ["provide-context", "AIR312"])
        self.assertTrue(all(h["dags"] == ["first"] for h in hits))
        self.assertEqual([d["upgrade_points"] for d in report["dags"]], [3, 0])

    def test_ruff_failure_cannot_report_a_clean_scan(self):
        self.project(MANUAL)
        with patch("ruff_checks.subprocess.run") as run:
            run.return_value.returncode = 2
            run.return_value.stderr = b"Ruff could not start"
            with self.assertRaisesRegex(ValueError, "Ruff could not start"):
                main.scan(self.root, *self.modules, ruff=True)

    def test_ruff_rejects_links_before_any_edits(self):
        self.project("from airflow.utils.dates import days_ago\\n" + MANUAL)
        path = self.root / "dags.py"
        before = path.read_bytes()
        (self.root / "linked.py").symlink_to(path)
        with self.assertRaisesRegex(ValueError, "links"):
            main.scan(self.root, *self.modules, fix=True)
        self.assertEqual(path.read_bytes(), before)

    def test_mismatched_script_is_never_loaded(self):
        with (
            patch.object(skill, "_git", return_value=b"untrusted"),
            patch.object(skill, "_load") as load,
        ):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                skill.load_skill(self.root)
            load.assert_not_called()

    def test_task_runtime_context_and_sensor_aliases(self):
        report = self.project("""
            from airflow.sdk import task as work, get_current_context as current
            @work()
            def notify(ti=None, dag_run=None):
                values = ti.dag_run.conf
                attempts = dag_run.get_task_instances()
                result = ti.get_dagrun().get_task_instance("extract")
                return current()["dag_run"].dag.dag_id
            def sensor(**context):
                run = context["dag_run"]
                return run.get_task_instance("upstream")
            def link(**kwargs):
                run = kwargs.get("dag_run")
                return run.dag.dag_id
            @work
            def check():
                ctx = current()
                run = ctx["dag_run"]
                return run.get_task_instances()
        """)
        self.assertEqual(
            [(h["line"], h["code"]) for h in report["findings"]],
            [
                (5, "ti-dag-run"),
                (6, "task-instance-lookup"),
                (7, "task-instance-lookup"),
                (8, "task-dag-id"),
                (11, "task-instance-lookup"),
                (14, "task-dag-id"),
                (19, "task-instance-lookup"),
            ],
        )
        self.assertTrue(all(h["severity"] == "review" for h in report["findings"]))

    def test_sdk_replacements_and_unrelated_methods_stay_clean(self):
        report = self.project("""
            from airflow.decorators import task
            @task
            def fixed(ti=None, dag_run=None):
                key = dag_run.dag_id
                states = ti.get_task_states(dag_id=key, run_ids=[dag_run.run_id])
                return ti.xcom_pull(task_ids="extract", key="finished_at")
            def service(dag_run, ti):
                return dag_run.get_task_instances(), ti.dag_run
            from airflow.sdk import get_current_context
            def client(get_current_context):
                return get_current_context()["dag_run"].get_task_instances()
            def sensor(**context):
                run = context["dag_run"]
                run = other_client()
                return run.get_task_instance(), context["app"].get_task_instances()
            @task
            def outer(ti=None):
                def helper(ti):
                    return ti.dag_run
                return helper(other_client())
        """)
        self.assertEqual(report["findings"], [])

    def test_task_helper_after_sdk_import_rewrite(self):
        source = """
            from airflow.sdk import DAG, task
            from airflow.models import Connection as Conn
            from sqlalchemy.orm.session import Session as DB
            with DAG("orders", schedule=None):
                @task
                def refresh():
                    return lookup()

            def lookup(db: DB):
                return db.query(Conn).first()
        """
        original = self.project(source)
        self.assertEqual(
            [(h["line"], h["code"]) for h in original["findings"]],
            [(11, "metadata-db")],
        )
        self.project(source.replace("airflow.models", "airflow.sdk"))
        status, report = self.cli(self.root, "--fail-on-blocker")
        self.assertEqual(status, 0)
        (hit,) = report["findings"]
        self.assertEqual((hit["line"], hit["code"]), (11, "sdk-orm-query"))
        self.assertEqual((hit["severity"], hit["dags"]), ("review", ["orders"]))
        self.assertIn("Connection.get()", hit["action"])
        self.assertIn("REST API", hit["action"])

    def test_injected_session_with_sdk_connection(self):
        report = self.project("""
            from airflow import sdk
            from airflow.utils.session import provide_session as inject
            @inject
            def helper(session=None):
                return session.query(sdk.Connection)
        """)
        self.assertEqual(
            [(h["line"], h["code"]) for h in report["findings"]],
            [(6, "sdk-orm-query")],
        )

    def test_sdk_lookup_and_unrelated_queries(self):
        report = self.project("""
            from airflow.sdk import Connection
            from sqlalchemy.orm import Session
            from app import Customer

            def helper(session: Session, client):
                client.query(Connection)
                session.query(Customer)
                return Connection.get("warehouse")

            def shadowed(session: Session, Connection):
                return session.query(Connection)

            def rebound(session: Session):
                from app import Connection
                return session.query(Connection)

            def service_only(session: Session):
                return session.query(Customer)
        """)
        self.assertEqual(report["findings"], [])


if __name__ == "__main__":
    from test_coverage import CoverageTests  # noqa: F401
    from test_legacy_checks import LegacyChecksTests  # noqa: F401
    from test_silent_data import SilentDataTests  # noqa: F401
    from test_workflow_detection import WorkflowDetectionTests  # noqa: F401

    unittest.main()
