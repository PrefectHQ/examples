import re
from datetime import date, timedelta

import dagster as dg
from first_context_pipeline.defs.support import Articles, shipping_rates

# Use the date of this sample export so the exercise is repeatable.
REVIEW_CUTOFF = date(2026, 12, 1) - timedelta(days=90)


@dg.asset(deps=[shipping_rates], automation_condition=dg.AutomationCondition.eager())
def faq_context(help_articles: Articles) -> Articles:
    """Keep the published articles in source order, including their IDs."""
    return [row for row in help_articles if row.get("status") == "published"]


@dg.asset_check(asset=faq_context, blocking=True)
def ready_for_support(faq_context: Articles) -> dg.AssetCheckResult:
    """Block the prompt if an article is unpublished or missing usable text."""
    invalid = [
        row.get("id") or "unknown"
        for row in faq_context
        if row.get("status") != "published"
        or not all(
            (row.get(field) or "").strip() for field in ("id", "question", "answer")
        )
    ]
    return dg.AssetCheckResult(
        passed=bool(faq_context) and not invalid,
        metadata={"article_count": len(faq_context), "invalid_ids": invalid},
    )


@dg.asset_check(
    asset=faq_context,
    blocking=True,
    additional_ins={"shipping_rates": dg.AssetIn(key="shipping_rates")},
)
def shipping_price_matches(
    faq_context: Articles, shipping_rates: dict[str, str]
) -> dg.AssetCheckResult:
    """The shipping FAQ should quote exactly one price, at the current rate."""
    quoted = [
        price
        for row in faq_context
        if row.get("id") == "shipping"
        for price in re.findall(r"\$\d+(?:[.,]\d+)*", row.get("answer") or "")
    ]
    expected = shipping_rates["standard"]
    return dg.AssetCheckResult(
        passed=quoted == [expected],
        metadata={"expected_price": expected, "quoted_prices": quoted},
    )


@dg.asset_check(asset=faq_context)
def recently_reviewed(faq_context: Articles) -> dg.AssetCheckResult:
    """Flag articles due for review without withholding the prompt."""
    stale = []
    for row in faq_context:
        try:
            reviewed = date.fromisoformat(row.get("reviewed_on") or "")
        except ValueError:
            reviewed = None
        if reviewed is None or reviewed < REVIEW_CUTOFF:
            stale.append(row.get("id") or "unknown")
    return dg.AssetCheckResult(
        passed=not stale,
        severity=dg.AssetCheckSeverity.WARN,
        metadata={"stale_ids": stale},
    )
