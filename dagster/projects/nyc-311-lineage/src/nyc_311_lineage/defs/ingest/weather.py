"""Daily Central Park weather from Open-Meteo.

A plain @asset next to the YAML components: components and Python
definitions load from the same defs folder and share one lineage graph.
"""

from datetime import date, timedelta

import dagster as dg
import pandas as pd
import requests
from dagster_duckdb import DuckDBResource

from nyc_311_lineage import incidents, policies

DAILY_FIELDS = ["temperature_2m_max", "temperature_2m_min", "precipitation_sum", "snowfall_sum"]


@dg.asset(
    key=["raw", "weather_daily"],
    group_name="ingest",
    owners=["team:data-platform"],
    deps=[dg.AssetKey(["open_meteo", "weather_api"])],
    kinds={"python", "duckdb"},
    partitions_def=policies.DAILY,
    tags={"daily": ""},
    backfill_policy=dg.BackfillPolicy.single_run(),
    automation_condition=policies.INGEST_DAILY_AT_6AM,
    freshness_policy=policies.RAW_DUE,
    retry_policy=dg.RetryPolicy(max_retries=2, delay=30),
    metadata={"dagster/table_name": "raw.weather_daily"},
)
def weather_daily(
    context: dg.AssetExecutionContext, duckdb: DuckDBResource
) -> dg.MaterializeResult:
    """Daily high, low, precipitation and snowfall for Central Park."""
    window = context.partition_time_window
    first, last = window.start.date(), (window.end - timedelta(days=1)).date()
    # The forecast API covers about the last three months; the archive
    # covers everything older.
    recent = first >= date.today() - timedelta(days=80)
    host = "api.open-meteo.com/v1/forecast" if recent else "archive-api.open-meteo.com/v1/archive"
    incidents.raise_if_outage(
        "weather_daily", f"https://{host}", context.run.tags, context.run.parent_run_id
    )
    response = requests.get(
        f"https://{host}",
        params={
            "latitude": 40.7812,
            "longitude": -73.9665,
            "daily": ",".join(DAILY_FIELDS),
            "start_date": first.isoformat(),
            "end_date": last.isoformat(),
            "timezone": policies.TIMEZONE,
        },
        timeout=60,
    )
    response.raise_for_status()
    daily = response.json()["daily"]
    df = pd.DataFrame(
        {"day": pd.to_datetime(daily["time"]).date, **{f: daily[f] for f in DAILY_FIELDS}}
    )

    with duckdb.get_connection() as conn:
        conn.execute("create schema if not exists raw")
        conn.execute("create table if not exists raw.weather_daily as select * from df limit 0")
        conn.execute("delete from raw.weather_daily where day between ? and ?", [first, last])
        conn.execute("insert into raw.weather_daily by name select * from df")

    return dg.MaterializeResult(metadata={"dagster/row_count": len(df)})
