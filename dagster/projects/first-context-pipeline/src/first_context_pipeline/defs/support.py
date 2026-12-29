import json
from pathlib import Path

import dagster as dg

ARTICLES = Path(__file__).parent.parent / "articles.json"
RATES = ARTICLES.with_name("shipping_rates.json")
Articles = list[dict[str, str | None]]


@dg.asset
def help_articles() -> Articles:
    """Read the help center export, including drafts."""
    return json.loads(ARTICLES.read_text(encoding="utf-8"))


@dg.asset
def shipping_rates() -> dict[str, str]:
    """Read the current prices independently of the help center."""
    return json.loads(RATES.read_text(encoding="utf-8"))


@dg.asset(
    automation_condition=dg.AutomationCondition.eager()
    & dg.AutomationCondition.all_deps_blocking_checks_passed()
)
def support_prompt(faq_context: Articles) -> str:
    """Format the checked articles for a support assistant."""
    entries = [
        f"[{row['id']}] {row['question']} {row['answer']}" for row in faq_context
    ]
    return "Answer from the FAQ and cite the article ID.\n" + "\n".join(entries)
