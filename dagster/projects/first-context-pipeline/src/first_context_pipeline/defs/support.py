import json
from pathlib import Path

import dagster as dg

ARTICLES = Path(__file__).parent.parent / "articles.json"


@dg.asset
def help_articles() -> list[dict[str, str]]:
    """Read the help center export, including drafts."""
    return json.loads(ARTICLES.read_text(encoding="utf-8"))


@dg.asset
def support_prompt(faq_context: list[dict[str, str]]) -> str:
    """Format the checked articles for a support assistant."""
    entries = [
        f"[{row['id']}] {row['question']} {row['answer']}" for row in faq_context
    ]
    return "Answer from the FAQ and cite the article ID.\n" + "\n".join(entries)
