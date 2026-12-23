import unittest

from first_context_pipeline.defs.faq import faq_context, ready_for_support
from first_context_pipeline.defs.support import help_articles, support_prompt

import dagster as dg

# Keep the expected check failure from printing a stack trace in a passing test.
QUIET = {"loggers": {"console": {"config": {"log_level": "CRITICAL"}}}}


class TestFAQ(unittest.TestCase):
    def test_only_published_answers_reach_the_prompt(self):
        result = dg.materialize_to_memory(
            [help_articles, faq_context, ready_for_support, support_prompt],
            run_config=QUIET,
        )
        (check,) = result.get_asset_check_evaluations()
        self.assertTrue(check.passed)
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
        ):
            with self.subTest(rows=rows):
                self.assertFalse(ready_for_support(rows).passed)

    def test_blank_answer_blocks_the_downstream_asset(self):
        @dg.asset(name="help_articles")
        def incomplete_articles():
            articles = help_articles()
            articles[0]["answer"] = "  "
            return articles

        result = dg.materialize_to_memory(
            [incomplete_articles, faq_context, ready_for_support, support_prompt],
            run_config=QUIET,
            raise_on_error=False,
        )
        self.assertFalse(result.success)
        (check,) = result.get_asset_check_evaluations()
        self.assertFalse(check.passed)
        self.assertEqual(result.asset_materializations_for_node("support_prompt"), [])
