"""Pin the lineage the README and blog post describe. No network needed."""

from datetime import datetime
from zoneinfo import ZoneInfo

import dagster as dg
import pytest

from nyc_311_lineage import incidents, policies
from nyc_311_lineage.definitions import defs


@pytest.fixture(scope="module")
def graph():
    return defs().resolve_asset_graph()


def select(graph, selection: str) -> set[str]:
    keys = dg.AssetSelection.from_string(selection).resolve(graph)
    return {k.to_user_string() for k in keys}


def test_everything_downstream_of_the_311_table(graph):
    assert select(graph, 'key:"raw/service_requests"+') == {
        "raw/service_requests",
        "staging/stg_service_requests",
        "intermediate/int_service_requests_enriched",
        "marts/fct_requests_daily",
        "marts/fct_agency_response_times",
        "marts/agency_sla_breaches",
        "marts/mart_complaints_vs_weather",
        "marts/mart_requests_per_capita",
        "analytics/borough_request_forecast",
        "exports/agency_sla_report",
        "hex/city_ops_dashboard",
        "google_sheets/agency_sla_tracker",
    }


def test_external_consumers_of_the_311_table(graph):
    assert select(graph, 'sinks(key:"raw/service_requests"+)') == {
        "hex/city_ops_dashboard",
        "google_sheets/agency_sla_tracker",
    }


def test_ops_reporting_owns_part_of_the_blast_radius(graph):
    assert select(graph, 'key:"raw/service_requests"+ and owner:"team:ops-reporting"') == {
        "marts/fct_agency_response_times",
        "marts/agency_sla_breaches",
        "exports/agency_sla_report",
        "google_sheets/agency_sla_tracker",
    }


def test_sheet_traces_back_to_public_data(graph):
    upstream = select(graph, '+key:"google_sheets/agency_sla_tracker"')
    assert "raw/service_requests" in upstream
    assert "reference/agency_sla_targets" in upstream
    assert "raw/weather_daily" not in upstream


def test_ingestion_depends_on_external_sources(graph):
    node = graph.get(dg.AssetKey(["raw", "service_requests"]))
    assert dg.AssetKey(["nyc_open_data", "311_service_requests"]) in node.parent_keys
    assert not graph.get(dg.AssetKey(["nyc_open_data", "311_service_requests"])).is_materializable


def test_blocking_check_guards_the_raw_table(graph):
    check = dg.AssetCheckKey(
        dg.AssetKey(["raw", "service_requests"]), "closed_requests_have_closed_date"
    )
    assert graph.get_check_spec(check).blocking


# Partitions, automation and freshness. See policies.py.

DAILY_ASSETS = {
    "raw/service_requests",
    "raw/weather_daily",
    "staging/stg_service_requests",
    "staging/stg_weather_daily",
    "intermediate/int_service_requests_enriched",
    "marts/fct_requests_daily",
    "marts/mart_complaints_vs_weather",
}


def test_day_level_assets_share_one_partitions_definition(graph):
    partitioned = {
        k.to_user_string() for k in graph.materializable_asset_keys if graph.get(k).partitions_def
    }
    assert partitioned == DAILY_ASSETS
    for key in partitioned:
        assert graph.get(dg.AssetKey.from_user_string(key)).partitions_def == policies.DAILY


def test_everything_built_from_311_data_has_a_deadline(graph):
    for key in select(graph, 'key:"raw/service_requests"+ and is:materializable'):
        assert graph.get(dg.AssetKey.from_user_string(key)).freshness_policy, key
    # Reference data that changes once a decade doesn't.
    assert not graph.get(dg.AssetKey(["reference", "agency_sla_targets"])).freshness_policy


def _requested(result) -> set[str]:
    return {r.key.to_user_string() for r in result.results if r.true_subset.size}


def _report(instance, keys, partition=None):
    for key in keys:
        instance.report_runless_asset_event(
            dg.AssetMaterialization(dg.AssetKey.from_user_string(key), partition=partition)
        )


def test_a_blocked_day_stops_everything_downstream(graph):
    """Simulate a morning with the automation sensor's own evaluation."""
    d = defs()
    downstream = select(graph, 'key:"raw/service_requests"+ and is:materializable')
    rolling = downstream - DAILY_ASSETS
    static = {
        k.to_user_string()
        for k in graph.materializable_asset_keys
        if not graph.get(k).partitions_def
    } - rolling
    instance = dg.DagsterInstance.ephemeral()
    # Only the last day before the incident was ever loaded.
    _report(instance, DAILY_ASSETS, partition="2026-12-06")
    _report(instance, rolling | static)

    tz = ZoneInfo(policies.TIMEZONE)
    before = dg.evaluate_automation_conditions(
        defs=d, instance=instance, evaluation_time=datetime(2026, 12, 9, 5, 0, tzinfo=tz)
    )
    # At 6am the raw tables and the daily dbt models are requested for
    # yesterday, in one run.
    morning = dg.evaluate_automation_conditions(
        defs=d,
        instance=instance,
        evaluation_time=datetime(2026, 12, 9, 6, 5, tzinfo=tz),
        cursor=before.cursor,
    )
    assert _requested(morning) == DAILY_ASSETS

    # The blocking check fails raw/service_requests for 2026-12-07, so that
    # partition never materializes. The raw weather loads fine, but the dbt
    # step for the day never starts: it reads the 311 table too.
    _report(instance, ["raw/weather_daily"], "2026-12-07")
    blocked = dg.evaluate_automation_conditions(
        defs=d,
        instance=instance,
        evaluation_time=datetime(2026, 12, 9, 6, 30, tzinfo=tz),
        cursor=morning.cursor,
    )
    # Nothing downstream of the 311 table runs: not the weather mart, which
    # needs both inputs, and not the rolling summaries or the exports.
    assert _requested(blocked) == set()

    # Once the day is backfilled, the rolling summaries and exports follow.
    _report(instance, DAILY_ASSETS, partition="2026-12-07")
    recovered = dg.evaluate_automation_conditions(
        defs=d,
        instance=instance,
        evaluation_time=datetime(2026, 12, 9, 7, 30, tzinfo=tz),
        cursor=blocked.cursor,
    )
    assert _requested(recovered) == rolling


def test_incident_can_come_from_a_run_tag(monkeypatch):
    monkeypatch.delenv(incidents.ENV_VAR, raising=False)
    tags = {incidents.RUN_TAG: "service_requests.closed_date, weather_daily.day"}
    assert incidents.dropped_columns("service_requests", tags) == {"closed_date"}
    assert incidents.dropped_columns("borough_population", tags) == set()
    assert incidents.dropped_columns("service_requests", {}) == set()


def test_outage_fails_the_first_run_but_not_its_reexecution(monkeypatch):
    import pytest
    import requests

    monkeypatch.delenv(incidents.ENV_VAR, raising=False)
    tags = {incidents.RUN_TAG: "weather_daily:outage"}
    with pytest.raises(requests.HTTPError, match="503"):
        incidents.raise_if_outage("weather_daily", "https://example.test", tags, None)
    incidents.raise_if_outage("weather_daily", "https://example.test", tags, "parent-run")
    incidents.raise_if_outage("service_requests", "https://example.test", tags, None)
    assert incidents.dropped_columns("weather_daily", tags) == set()
