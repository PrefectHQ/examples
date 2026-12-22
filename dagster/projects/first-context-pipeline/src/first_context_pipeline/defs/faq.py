import dagster as dg


@dg.asset
def faq_context(help_articles: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep the published articles in source order, including their IDs."""
    return [row for row in help_articles if row["status"] == "published"]


@dg.asset_check(asset=faq_context, blocking=True)
def ready_for_support(faq_context: list[dict[str, str]]) -> dg.AssetCheckResult:
    """Block the prompt if an article is unpublished or missing usable text."""
    invalid = [
        row.get("id") or "unknown"
        for row in faq_context
        if row.get("status") != "published"
        or not all(row.get(field, "").strip() for field in ("id", "question", "answer"))
    ]
    return dg.AssetCheckResult(
        passed=bool(faq_context) and not invalid,
        metadata={"article_count": len(faq_context), "invalid_ids": invalid},
    )
