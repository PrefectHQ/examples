"""The partner feed failure must stay visible after conversion, and the audit must still publish."""

import dagster as dg

from shop_dagster.defs.warehouse_audit_checks import (
    PARTNER_FEED,
    partner_feed_delivered,
)


def test_missing_feed_publishes_alerts_and_fails_the_check():
    import main

    signals = main.run_audit()
    assert signals["run_succeeded"]
    assert signals["audit_published"]
    assert signals["legacy_alert"] == ["probe_partner_feed"]
    # The converter catches the error to reproduce all_done, so Dagster records a successful step.
    assert signals["partner_feed_step"] == "STEP_SUCCESS"
    assert signals["partner_feed_check_passed"] is False


def test_check_passes_when_the_step_recorded_no_failure():
    @dg.asset(key=PARTNER_FEED)
    def delivered_feed():
        return "/data/partner/feed_2026-12-01.csv"

    result = dg.materialize(
        [delivered_feed, partner_feed_delivered],
        instance=dg.DagsterInstance.ephemeral(),
    )
    [evaluation] = result.get_asset_check_evaluations()
    assert evaluation.passed
