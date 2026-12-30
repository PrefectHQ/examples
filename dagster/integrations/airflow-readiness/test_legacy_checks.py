"""Regression cases for two Airflow 3 failures that survive automated edits."""

import ast
import unittest
from textwrap import dedent

from checks import RULES, python_hits


def findings(source):
    return sorted(python_hits(ast.parse(dedent(source).strip())))


class LegacyChecksTests(unittest.TestCase):
    def test_shared_factory_reports_the_argument_once(self):
        source = """
            from airflow.providers.standard.operators.python import BranchPythonOperator as Branch
            def build(dag):
                return Branch(
                    task_id="choose",
                    provide_context=True,
                    python_callable=choose,
                    dag=dag,
                )
            build(first)
            build(second)
        """
        self.assertEqual(findings(source), [(5, "provide-context")])
        self.assertEqual(RULES["provide-context"][0], "blocker")
        self.assertEqual(findings(source.replace("provide_context=True,", "")), [])

    def test_explicit_false_is_also_rejected(self):
        self.assertEqual(
            findings("""
                import airflow.operators.python as ops
                from airflow.operators.python_operator import PythonOperator
                ops.ShortCircuitOperator(provide_context=False)
                PythonOperator(provide_context=False)
            """),
            [(3, "provide-context"), (4, "provide-context")],
        )

    def test_custom_operators_and_shadowed_names(self):
        self.assertEqual(
            findings("""
                from airflow.operators.python import PythonOperator as Run
                from .airflow.operators.python import PythonOperator as Relative
                def build(Run):
                    Run(provide_context=True)
                def custom():
                    Run = other
                    Run(provide_context=True)
                Relative(provide_context=True)
                custom.PythonOperator(provide_context=True)
                Run(op_kwargs={"provide_context": True})
                Run(python_callable=choose)
            """),
            [],
        )

    def test_subdag_breaks_on_import_before_either_call(self):
        self.assertEqual(
            findings("""
                from airflow.operators.subdag import SubDagOperator as Child
                Child(task_id="first")
                Child(task_id="second")
            """),
            [(1, "subdag-import")],
        )
        self.assertEqual(RULES["subdag-import"][0], "blocker")
        self.assertEqual(
            findings("import airflow.operators.subdag as old"),
            [(1, "subdag-import")],
        )
        self.assertEqual(
            findings("""
                from other import SubDagOperator
                from .airflow.operators.subdag import SubDagOperator
                from airflow.sdk import TaskGroup
                TaskGroup(group_id="child")
            """),
            [],
        )

    def test_compatibility_branches_need_review(self):
        self.assertEqual(
            findings("""
                from airflow.operators.python import PythonOperator
                try:
                    from airflow.operators import subdag
                except ImportError:
                    from airflow.sdk import TaskGroup
                if legacy:
                    PythonOperator(provide_context=True)
            """),
            [(3, "subdag-review"), (7, "provide-context-review")],
        )
        for code in ("subdag-review", "provide-context-review"):
            self.assertEqual(RULES[code][0], "review")
