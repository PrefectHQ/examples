"""Materialize the prompt locally without calling a language model."""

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


def main() -> None:
    result = dg.materialize_to_memory(
        [
            help_articles,
            shipping_rates,
            faq_context,
            ready_for_support,
            shipping_price_matches,
            recently_reviewed,
            support_prompt,
        ],
        run_config={"loggers": {"console": {"config": {"log_level": "ERROR"}}}},
    )
    checks = result.get_asset_check_evaluations()
    for check in sorted(checks, key=lambda check: check.check_name):
        if check.passed:
            print(f"{check.check_name} passed")
        else:
            print(
                f"{check.check_name} WARN: {', '.join(check.metadata['stale_ids'].value)}"
            )
    print(result.output_for_node("support_prompt"))


if __name__ == "__main__":
    main()
