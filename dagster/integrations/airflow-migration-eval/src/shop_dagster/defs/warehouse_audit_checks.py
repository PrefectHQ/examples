"""Hand-written after conversion: make the partner feed failure visible to Dagster.

The converter reproduces Airflow's all_done trigger rule by catching a task's error and passing a
"failed" value downstream, so Dagster records the step as a success. The converted on_failure_callback
still runs, but anything Dagster-native that watches for failures sees green. This check reads the
metadata the converted step records when it fails and turns it into a failed asset check.
"""

import dagster as dg

PARTNER_FEED = dg.AssetKey(["warehouse_audit", "probe_partner_feed"])


@dg.asset_check(
    asset=PARTNER_FEED, description="Fails when the partner feed was not delivered."
)
def partner_feed_delivered(
    context: dg.AssetCheckExecutionContext,
) -> dg.AssetCheckResult:
    event = context.instance.get_latest_materialization_event(PARTNER_FEED)
    metadata = (
        event.asset_materialization.metadata
        if event and event.asset_materialization
        else {}
    )
    state = metadata.get("airflow/state")
    failed = state is not None and state.value == "failed"
    error = metadata["error"].value if failed and "error" in metadata else ""
    return dg.AssetCheckResult(
        passed=not failed,
        severity=dg.AssetCheckSeverity.ERROR,
        metadata={"error": error},
    )
