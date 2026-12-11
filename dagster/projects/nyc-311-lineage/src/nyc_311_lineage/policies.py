"""When data is due, in one place: partitions, automation and freshness.

The Python assets import these directly. The YAML components read them as
template variables (`template_vars_module: nyc_311_lineage.policies`), so
the 311 ingest, the dbt models and the exports all agree on what "a day" is
and when each layer is due.

The deadlines cascade: raw data by 7am, dbt marts by 8am, the ops team's
exports by 9am (New York time). When an upstream day is blocked, the UI
shows every downstream asset going overdue in that order.
"""

from datetime import timedelta

import dagster as dg

from nyc_311_lineage.paths import DBT_PROJECT_DIR

TIMEZONE = "America/New_York"

# One partition per calendar day in New York. The latest partition is the
# day before yesterday: NYC Open Data publishes 311 requests with about a
# day's lag, so at 6am yesterday's partition holds a few hundred of its
# roughly 12,000 requests.
PARTITIONS_START = "2026-11-01"
DAILY = dg.DailyPartitionsDefinition(start_date=PARTITIONS_START, timezone=TIMEZONE, end_offset=-1)

# Ingest the latest partition at 6am. (`on_cron` would also wait for the
# upstream assets to update, but those are external: Dagster never sees
# them update.)
INGEST_DAILY_AT_6AM = (
    dg.AutomationCondition.in_latest_time_window()
    & dg.AutomationCondition.cron_tick_passed("0 6 * * *", TIMEZONE).since_last_handled()
).with_label("daily at 6am")

# Everything downstream runs as soon as its inputs update, and waits while
# an input is missing or still running. A day whose raw data was blocked by
# a check stays missing, so nothing downstream of it runs on bad data.
ON_UPSTREAM_UPDATE = dg.AutomationCondition.eager()

# The rolling summaries aren't partitioned, so to `eager()` every day since
# PARTITIONS_START is an input, and a day nobody backfilled counts as
# missing forever. Drop that one clause: they still wait for in-progress
# inputs, and a blocked day never updates, so it never triggers them.
ROLLUP_ON_UPSTREAM_UPDATE = (
    dg.AutomationCondition.eager()
    .without(~dg.AutomationCondition.any_deps_missing())
    .with_label("eager, ignoring days never loaded")
)


def due_by(hour: int) -> dg.FreshnessPolicy:
    """Materialized after the 6am ingest, and before `hour`:00 New York time."""
    return dg.FreshnessPolicy.cron(
        deadline_cron=f"0 {hour} * * *",
        lower_bound_delta=timedelta(hours=hour - 6),
        timezone=TIMEZONE,
    )


RAW_DUE = due_by(7)
MARTS_DUE = due_by(8)
EXPORTS_DUE = due_by(9)


# Template variables for the YAML components.


@dg.template_var
def on_upstream_update() -> dg.AutomationCondition:
    return ON_UPSTREAM_UPDATE


@dg.template_var
def rollup_on_upstream_update() -> dg.AutomationCondition:
    return ROLLUP_ON_UPSTREAM_UPDATE


@dg.template_var
def marts_due() -> dg.FreshnessPolicy:
    return MARTS_DUE


@dg.template_var
def dbt_project_dir() -> str:
    # Not {{ project_root }}: in a hosted deploy that's site-packages.
    return str(DBT_PROJECT_DIR)
