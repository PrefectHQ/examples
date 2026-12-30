"""Workflow coverage controls. The fixture modules are parsed, never executed."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

import skill

import main


class WorkflowDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = os.environ.get("SKILLS_REPO")
        cls.modules = skill.load_skill(Path(repo) if repo else None)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, source):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source).strip() + "\n")

    def scan(self):
        return main.scan(self.root, *self.modules)

    def test_config_class_uses_literal_parameter_without_loading_the_module(self):
        self.write(
            "dags/lib/config.py",
            """
            raise RuntimeError("must never be imported")
            class Config:
                def __init__(self, name, schedule):
                    self.dag_id = f"load_{name.lower()}"
                    self.schedule = schedule
            """,
        )
        for name in ("East", "WEST"):
            self.write(
                f"dags/{name}.py",
                f"""
                from airflow.sdk import DAG
                from airflow.providers.standard.operators.empty import EmptyOperator
                from lib.config import Config as Source
                source = Source(name="{name}", schedule=lookup())
                with DAG(dag_id=source.dag_id, schedule_interval="@daily"):
                    EmptyOperator(task_id="publish")
                """,
            )
        report = self.scan()
        self.assertFalse(report["incomplete"])
        self.assertEqual(
            [d["dag_id"] for d in report["dags"]], ["load_east", "load_west"]
        )
        self.assertEqual([d["dagster"]["tasks"] for d in report["dags"]], [1, 1])
        self.assertCountEqual(
            [f["dags"] for f in report["findings"]], [["load_east"], ["load_west"]]
        )

    def test_config_with_overrides_or_runtime_data_stays_incomplete(self):
        for source in (
            "cfg = Config(name=lookup())",
            'cfg = Config(name="A", **options)',
            'cfg = Config(name="A")\ncfg.dag_id = other',
            'cfg = Config(name="A")\npatch(cfg)',
        ):
            with self.subTest(source=source):
                self.write(
                    "flow.py",
                    "from airflow.sdk import DAG\n"
                    "class Config:\n"
                    "    def __init__(self, name): self.dag_id = name\n"
                    f"{source}\n"
                    "with DAG(dag_id=cfg.dag_id): pass",
                )
                self.assertFalse(self.scan()["dags"])
        for assignment in (
            "if enabled: self.dag_id = name",
            "name = override(name); self.dag_id = name",
            "self.dag_id = name; self.dag_id = override()",
            "self.dag_id = name; setattr(self, field, other)",
            'self.dag_id = f"{name.custom()}"',
        ):
            with self.subTest(assignment=assignment):
                self.write(
                    "flow.py",
                    f"""
                    from airflow.sdk import DAG
                    class Config:
                        def __init__(self, name):
                            {assignment}
                    cfg = Config(name="A")
                    with DAG(dag_id=cfg.dag_id): pass
                    """,
                )
                self.assertFalse(self.scan()["dags"])

    def test_only_an_unambiguous_read_only_dict_supplies_an_id(self):
        for mapping, update, expected in (
            ('"ID": NAME, "runtime": lookup()', "", ["sales"]),
            ('"ID": NAME, "ID": "other"', "", []),
            ('"ID": NAME, **runtime', "", []),
            ('"ID": NAME', 'cfg["ID"] = override()', []),
            ('"ID": NAME', "cfg.update(values)", []),
            ('"ID": NAME', "another = cfg", []),
        ):
            with self.subTest(mapping=mapping, update=update):
                self.write(
                    "flow.py",
                    f"""
                    from airflow.sdk import DAG
                    NAME = "sales"
                    cfg = {{{mapping}}}
                    {update}
                    with DAG(cfg["ID"], schedule=None) as dag:
                        pass
                    """,
                )
                report = self.scan()
                self.assertEqual(
                    [d["dag_id"] for d in report["dags"]],
                    expected,
                )

    def test_derived_filename_requires_an_unshadowed_module_and_path(self):
        for update, expected in (
            ("", ["report_daily", "report_weekly"]),
            ('__file__ = "fake.py"', []),
            ("os = replacement", []),
        ):
            with self.subTest(update=update):
                self.write(
                    "report.py",
                    f"""
                    import os
                    from airflow.sdk import DAG
                    {update}
                    NAME: str = os.path.basename(__file__).replace(".pyc", "").replace(".py", "")
                    a = DAG(f"{{NAME}}_daily", schedule="@daily")
                    b = DAG(f"{{NAME}}_weekly", schedule="@weekly")
                    """,
                )
                self.assertEqual(
                    [row["dag_id"] for row in self.scan()["dags"]], expected
                )

    def test_named_list_loop_requires_one_read_and_unconditional_tasks(self):
        for change, extra in (
            ("", ""),
            ("regions.extend(lookup())", ""),
            ("alias = regions", ""),
            ("", 'if region == "east": stop()'),
        ):
            with self.subTest(change=change, extra=extra):
                self.write(
                    "regions.py",
                    f"""
                    from airflow.sdk import DAG
                    from airflow.providers.standard.operators.empty import EmptyOperator
                    regions = ["east", "west"]
                    {change}
                    for region in regions:
                        with DAG(f"{{region}}", schedule=None) as dag:
                            prep = EmptyOperator(task_id="prep")
                        done = EmptyOperator(task_id="done", dag=dag)
                        prep >> done
                        {extra}
                    """,
                )
                report = self.scan()
                if change or extra:
                    self.assertTrue(report["incomplete"])
                    self.assertFalse(report["dags"])
                else:
                    self.assertEqual(
                        [
                            (row["dag_id"], row["dagster"]["tasks"])
                            for row in report["dags"]
                        ],
                        [("east", 2), ("west", 2)],
                    )

    def test_positional_decorator_uses_the_registered_name_for_date_warnings(self):
        self.write(
            "flow.py",
            """
            from airflow.decorators import dag
            from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator

            @dag("billing", schedule="0 2 * * *")
            def billing_dag():
                SQLExecuteQueryOperator(task_id="summarize", sql="orders.sql")

            billing_dag()
            @dag(schedule=None)
            def reconcile():
                pass

            reconcile()
            """,
        )
        self.write(
            "orders.sql",
            """
            SELECT COUNT(*) FROM orders
            WHERE created_at >= '{{ data_interval_start }}'
              AND created_at < '{{ data_interval_end }}'
            """,
        )
        report = self.scan()
        self.assertEqual(
            [row["dag_id"] for row in report["dags"]], ["billing", "reconcile"]
        )
        self.assertEqual(report["dags"][0]["dagster"]["tasks"], 1)
        (hit,) = report["findings"]
        self.assertEqual((hit["code"], hit["dags"]), ("empty-window", ["billing"]))

    def test_imported_literal_and_local_interpolation_own_their_tasks(self):
        self.write(
            "dags/pipeline/config.py",
            """
            raise AssertionError("do not import")
            DAG_ID: str = "news"
        """,
        )
        self.write(
            "dags/news.py",
            """
            from airflow.sdk import DAG
            from pipeline.config import DAG_ID as WORKFLOW
            from airflow.providers.standard.operators.empty import EmptyOperator
            with DAG(dag_id=WORKFLOW, schedule_interval="@daily"):
                EmptyOperator(task_id="publish")
        """,
        )
        self.write(
            "dags/billing.py",
            """
            from airflow.sdk import DAG
            TEAM = "finance"
            WORKFLOW = f"{TEAM}_billing"
            with DAG(dag_id=WORKFLOW, schedule=None):
                pass
            with DAG(dag_id=f"fixed", schedule=None):
                pass
        """,
        )
        report = self.scan()
        self.assertFalse(report["incomplete"])
        rows = {row["dag_id"]: row for row in report["dags"]}
        self.assertEqual(set(rows), {"news", "finance_billing", "fixed"})
        self.assertEqual(rows["news"]["dagster"]["tasks"], 1)
        self.assertEqual(rows["finance_billing"]["dagster"]["tasks"], 0)
        self.assertEqual(report["findings"][0]["dags"], ["news"])

    def test_same_id_expression_in_two_files_cannot_share_task_estimates(self):
        self.write(
            "one.py",
            """
            from airflow.sdk import DAG
            ID = f"one"
            with DAG(dag_id=ID, schedule=None):
                pass
        """,
        )
        alone = self.scan()["dags"][0]
        self.write(
            "two.py",
            """
            from airflow.sdk import DAG
            from airflow.providers.standard.operators.empty import EmptyOperator
            ID = f"two"
            with DAG(dag_id=ID, schedule=None):
                EmptyOperator(task_id="publish")
        """,
        )
        rows = self.scan()["dags"]
        self.assertEqual(rows[0], alone)
        self.assertEqual(rows[1]["dagster"]["tasks"], 1)

    def test_ambiguous_or_reassigned_imports_are_unresolved(self):
        self.write(
            "dags/flow.py",
            """
            from airflow.sdk import DAG
            from settings import DAG_ID
            with DAG(dag_id=DAG_ID, schedule=None):
                pass
        """,
        )
        self.write("settings.py", 'DAG_ID = "one"')
        self.write("dags/settings.py", 'DAG_ID = "two"')
        self.assertFalse(self.scan()["dags"])
        (self.root / "settings.py").unlink()
        for source in (
            'DAG_ID = "one"\nif flag: DAG_ID = "two"',
            "DAG_ID = lookup()",
            'DAG_ID = "PLACEHOLDER_PROJECT"',
            'DAG_ID = f"{env.name}"',
        ):
            with self.subTest(source=source):
                self.write("dags/settings.py", source)
                report = self.scan()
                self.assertFalse(report["dags"])
                self.assertTrue(report["incomplete"])

    def test_loop_assigns_findings_and_tasks_to_both_owners(self):
        self.write(
            "flow.py",
            """
            from airflow.sdk import DAG
            from airflow.providers.standard.operators.empty import EmptyOperator
            for region in ("east", "west"):
                with DAG(dag_id=f"sales_{region}", schedule_interval="@daily"):
                    EmptyOperator(task_id="publish")
        """,
        )
        report = self.scan()
        self.assertFalse(report["incomplete"])
        names = ["sales_east", "sales_west"]
        self.assertEqual([row["dag_id"] for row in report["dags"]], names)
        self.assertEqual(report["findings"][0]["dags"], names)
        for row in report["dags"]:
            self.assertEqual(row["upgrade_points"], 2)
            self.assertEqual(row["dagster"]["tasks"], 1)

    def test_positional_loop_wont_assign_conditional_tasks_to_every_workflow(self):
        self.write(
            "flow.py",
            """
            from airflow.sdk import DAG
            from airflow.providers.standard.operators.empty import EmptyOperator
            for dc in ["east", "west"]:
                with DAG(f"daily_{dc}", schedule="@daily") as dag:
                    EmptyOperator(task_id="fetch", op_kwargs={"dc": dc})
        """,
        )
        report = self.scan()
        self.assertEqual(
            [r["dag_id"] for r in report["dags"]], ["daily_east", "daily_west"]
        )
        self.assertTrue(all(d["dagster"]["tasks"] == 1 for d in report["dags"]))
        for arg in ('f"daily_{dc}"', 'dag_id=f"daily_{dc}"'):
            with self.subTest(arg=arg):
                self.write(
                    "flow.py",
                    f"""
                    from airflow.sdk import DAG
                    from airflow.providers.standard.operators.empty import EmptyOperator
                    for dc in ["east", "west"]:
                        with DAG({arg}, schedule="@daily") as dag:
                            if dc == "east":
                                EmptyOperator(task_id="only_east")
                """,
                )
                report = self.scan()
                self.assertTrue(report["incomplete"])
                self.assertFalse(report["dags"])

    def test_module_constant_replaces_the_decorated_function_name(self):
        self.write("dags/db/constants.py", 'DAG_ID = "staging_restore"')
        for statement in (
            "from db import constants as cfg",
            "import db.constants as cfg",
        ):
            with self.subTest(statement=statement):
                self.write(
                    "dags/database.py",
                    f"""
                    from airflow.sdk import dag
                    {statement}
                    @dag(dag_id=cfg.DAG_ID, schedule=None)
                    def restore():
                        pass
                    restore()
                """,
                )
                report = self.scan()
                self.assertEqual(
                    [r["dag_id"] for r in report["dags"]], ["staging_restore"]
                )

    def test_mutable_module_constant_cannot_supply_a_workflow_id(self):
        self.write("config.py", 'DAG_ID = "original"')
        for update in (
            "config.DAG_ID = generated",
            "if flag: config.DAG_ID = override",
            "setattr(config, 'DAG_ID', other)",
            "config = replacement",
            "other = config",
        ):
            with self.subTest(update=update):
                self.write(
                    "dags/flow.py",
                    f"""
                    from airflow.sdk import DAG
                    import config
                    {update}
                    with DAG(dag_id=config.DAG_ID, schedule=None):
                        pass
                """,
                )
                report = self.scan()
                self.assertTrue(report["incomplete"])
                self.assertFalse(report["dags"])

    def test_runtime_decorator_id_does_not_invent_a_static_function_name(self):
        self.write(
            "flow.py",
            """
            from airflow.sdk import dag
            @dag(dag_id=lookup(), schedule=None)
            def sales():
                pass
            sales()
        """,
        )
        self.assertFalse(self.scan()["dags"])

    def test_factory_tasks_never_inflate_same_id_static_estimate(self):
        self.write(
            "flow.py",
            """
            from airflow.sdk import DAG
            with DAG("orders", schedule=None):
                pass
        """,
        )
        alone = self.scan()["dags"]
        self.write(
            "factory.py",
            """
            from airflow.sdk import DAG
            from airflow.providers.standard.operators.empty import EmptyOperator
            def build():
                with DAG("orders", schedule=None) as generated:
                    EmptyOperator(task_id="factory_task")
                return generated
        """,
        )
        self.assertEqual(self.scan()["dags"], alone)

    def test_runtime_loops_and_repeated_templates_stay_partial(self):
        self.write(
            "flow.py",
            """
            from airflow.sdk import DAG
            for region in get_regions():
                with DAG(dag_id=f"sales_{region}", schedule=None):
                    pass
        """,
        )
        for name in ("one.py", "two.py"):
            self.write(
                name,
                """
                from airflow.sdk import DAG
                PROJECT = "placeholder"
                with DAG(dag_id=f"{PROJECT}_billing", schedule=None):
                    pass
            """,
            )
        report = self.scan()
        self.assertTrue(report["incomplete"])
        self.assertFalse(report["dags"])

    def test_unscored_factories_preserve_origin_and_literal_id(self):
        self.write(
            "src/pipeline/build.py",
            """
            from airflow.sdk import DAG
            def build(dag_id):
                with DAG(dag_id=dag_id, schedule="@daily") as dag:
                    pass
                return dag
        """,
        )
        self.write(
            "dags/orders.py",
            """
            from pipeline.build import build
            orders = build(dag_id="orders")
            another = build(dag_id=lookup())
        """,
        )
        report = self.scan()
        self.assertTrue(report["incomplete"])
        self.assertFalse(report["dags"])
        first, second = report["factory_calls"]
        self.assertEqual(
            first,
            {
                "file": "dags/orders.py",
                "line": 2,
                "dag_id": "orders",
                "factory": "build",
                "factory_file": "src/pipeline/build.py",
                "factory_line": 3,
            },
        )
        self.assertIsNone(second["dag_id"])
        self.assertIn(
            "Unscored factory calls: 2 (1 with a static ID)", main.render(report)
        )

    def test_factory_method_and_chained_constructor_require_known_instance(self):
        self.write(
            "dags/builder.py",
            """
            from airflow.sdk import DAG
            class Builder:
                def create(self):
                    dag = DAG(dag_id=self.config["name"])
                    return dag
        """,
        )
        self.write(
            "dags/layers.py",
            """
            from builder import Builder
            instance = Builder()
            instance.create()
            second = Builder().create()
            unrelated.create()
        """,
        )
        sites = self.scan()["factory_calls"]
        self.assertEqual([site["line"] for site in sites], [3, 4])
        self.assertTrue(all(site["dag_id"] is None for site in sites))

    def test_ambiguous_or_unrelated_builder_never_claims_an_id(self):
        self.write(
            "lib/build.py",
            """
            from airflow.sdk import DAG
            def build(dag_id):
                dag_id = transform(dag_id)
                dag = DAG(dag_id=dag_id)
                return dag
        """,
        )
        self.write(
            "dags/flow.py",
            """
            from lib.build import build
            flow = build(dag_id="before")
        """,
        )
        self.write(
            "dags/noise.py",
            """
            from other.module import build
            unrelated = build(dag_id="unrelated")
        """,
        )
        (site,) = self.scan()["factory_calls"]
        self.assertIsNone(site["dag_id"])
        self.write("other/lib/build.py", "def build(dag_id): pass")
        self.assertNotIn("factory_calls", self.scan())


if __name__ == "__main__":
    unittest.main()
