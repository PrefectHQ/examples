"""Materialize the prompt locally without calling a language model."""

from first_context_pipeline.defs.faq import faq_context, ready_for_support
from first_context_pipeline.defs.support import help_articles, support_prompt

import dagster as dg


def main() -> None:
    result = dg.materialize_to_memory(
        [help_articles, faq_context, ready_for_support, support_prompt],
        run_config={"loggers": {"console": {"config": {"log_level": "ERROR"}}}},
    )
    (check,) = result.get_asset_check_evaluations()
    if not check.passed:
        raise RuntimeError("The FAQ check failed.")
    print(f"{check.check_name} passed")
    print(result.output_for_node("support_prompt"))


if __name__ == "__main__":
    main()
