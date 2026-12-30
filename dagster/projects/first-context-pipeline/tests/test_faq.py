import unittest

from first_context_pipeline.defs.faq import (
    faq_context,
    ready_for_support,
    recently_reviewed,
    shipping_price_matches,
)
from first_context_pipeline.defs.support import (
    help_articles,
    shipping_rates,
    support_prompt,
)

import dagster as dg

# Keep expected check failures from printing stack traces in passing tests.
QUIET = {"loggers": {"console": {"config": {"log_level": "CRITICAL"}}}}
CHECKS = [ready_for_support, shipping_price_matches, recently_reviewed]
ASSETS = [help_articles, shipping_rates, faq_context, support_prompt]


@dg.asset(name="shipping_rates")
def higher_rates():
    return {"standard": "$7"}


class TestFAQ(unittest.TestCase):
    def test_old_tracking_article_warns_but_published_answers_reach_the_prompt(self):
        result = dg.materialize_to_memory([*ASSETS, *CHECKS], run_config=QUIET)
        checks = {c.check_name: c for c in result.get_asset_check_evaluations()}
        self.assertTrue(checks["ready_for_support"].passed)
        self.assertTrue(checks["shipping_price_matches"].passed)
        warning = checks["recently_reviewed"]
        self.assertFalse(warning.passed)
        self.assertEqual(warning.severity, dg.AssetCheckSeverity.WARN)
        self.assertEqual(warning.metadata["stale_ids"].value, ["tracking"])
        shipping, _, tracking = help_articles()
        self.assertEqual(result.output_for_node("faq_context"), [shipping, tracking])
        prompt = result.output_for_node("support_prompt")
        self.assertIn("[shipping] How much is standard shipping?", prompt)
        self.assertIn("Standard shipping costs $5 per order.", prompt)
        self.assertIn("[tracking] Where is my tracking link?", prompt)
        self.assertNotIn("Standard shipping is free.", prompt)

    def test_bad_context_fails_the_check(self):
        article, draft, _ = help_articles()
        for rows in (
            [],
            [article, draft],
            [{**article, "id": ""}],
            [{**article, "question": "  "}],
            [{**article, "answer": "  "}],
        ):
            with self.subTest(rows=rows):
                self.assertFalse(ready_for_support(rows).passed)

    def test_null_answer_identifies_the_article_and_blocks_the_prompt(self):
        @dg.asset(name="help_articles")
        def incomplete_articles():
            articles = help_articles()
            articles[2]["answer"] = None
            return articles

        result = dg.materialize_to_memory(
            [incomplete_articles, shipping_rates, faq_context, *CHECKS, support_prompt],
            run_config=QUIET,
            raise_on_error=False,
        )
        checks = {c.check_name: c for c in result.get_asset_check_evaluations()}
        self.assertFalse(checks["ready_for_support"].passed)
        self.assertEqual(
            checks["ready_for_support"].metadata["invalid_ids"].value, ["tracking"]
        )
        self.assertTrue(checks["shipping_price_matches"].passed)
        self.assertEqual(result.asset_materializations_for_node("support_prompt"), [])

    def test_wrong_price_blocks_an_otherwise_complete_answer(self):
        result = dg.materialize_to_memory(
            [help_articles, higher_rates, faq_context, *CHECKS, support_prompt],
            run_config=QUIET,
            raise_on_error=False,
        )
        checks = {c.check_name: c for c in result.get_asset_check_evaluations()}
        self.assertTrue(checks["ready_for_support"].passed)
        self.assertFalse(checks["shipping_price_matches"].passed)
        self.assertEqual(result.asset_materializations_for_node("support_prompt"), [])

    def test_price_must_be_unambiguous(self):
        article = help_articles()[0]
        for answer in ("Free shipping.", "$50", "$5.99", "$5 or $7", None):
            with self.subTest(answer=answer):
                self.assertFalse(
                    shipping_price_matches(
                        [{**article, "answer": answer}], shipping_rates()
                    ).passed
                )

    def test_review_window(self):
        article = help_articles()[0]
        self.assertTrue(
            recently_reviewed([{**article, "reviewed_on": "2026-09-02"}]).passed
        )
        for reviewed in ("2026-09-01", None, "unknown"):
            with self.subTest(reviewed=reviewed):
                self.assertFalse(
                    recently_reviewed([{**article, "reviewed_on": reviewed}]).passed
                )

    def test_rate_change_rechecks_context_and_failed_check_stops_automation(self):
        defs = dg.Definitions(assets=ASSETS, asset_checks=CHECKS)
        with dg.DagsterInstance.ephemeral() as instance:

            def tick(cursor=None):
                return dg.evaluate_automation_conditions(
                    defs=defs,
                    instance=instance,
                    cursor=cursor,
                    asset_selection=dg.AssetSelection.all(),
                )

            dg.materialize_to_memory(
                [*ASSETS, *CHECKS], instance=instance, run_config=QUIET
            )
            baseline = tick()
            dg.materialize_to_memory(
                [higher_rates], instance=instance, run_config=QUIET
            )
            changed = tick(baseline.cursor)
            self.assertEqual(changed.get_num_requested(dg.AssetKey("faq_context")), 1)

            failed = dg.materialize_to_memory(
                [help_articles, higher_rates, faq_context, *CHECKS],
                instance=instance,
                run_config=QUIET,
                raise_on_error=False,
            )
            self.assertFalse(failed.success)
            blocked = tick(changed.cursor)
            self.assertEqual(
                blocked.get_num_requested(dg.AssetKey("support_prompt")), 0
            )

            dg.materialize_to_memory(
                [help_articles, shipping_rates, faq_context, *CHECKS],
                instance=instance,
                run_config=QUIET,
            )
            restored = tick(blocked.cursor)
            self.assertEqual(
                restored.get_num_requested(dg.AssetKey("support_prompt")), 1
            )
