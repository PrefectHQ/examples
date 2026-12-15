"""Python assets downstream of the dbt marts.

These aren't dbt models, so dbt can't work out their column lineage. Each one
attaches it as `dagster/column_lineage` metadata instead, so the column graph
doesn't stop at the edge of the dbt project.
"""

import dagster as dg
from dagster_duckdb import DuckDBResource

from nyc_311_lineage import policies
from nyc_311_lineage.paths import DATA_DIR

FCT_REQUESTS_DAILY = dg.AssetKey(["marts", "fct_requests_daily"])
AGENCY_SLA_BREACHES = dg.AssetKey(["marts", "agency_sla_breaches"])


def _from(asset_key: dg.AssetKey, *columns: str) -> list[dg.TableColumnDep]:
    return [dg.TableColumnDep(asset_key=asset_key, column_name=c) for c in columns]


@dg.asset(
    key=["analytics", "borough_request_forecast"],
    group_name="analytics",
    owners=["team:city-analytics"],
    deps=[FCT_REQUESTS_DAILY],
    kinds={"python", "duckdb"},
    automation_condition=policies.ROLLUP_ON_UPSTREAM_UPDATE,
    freshness_policy=policies.EXPORTS_DUE,
    metadata={"dagster/table_name": "analytics.borough_request_forecast"},
)
def borough_request_forecast(duckdb: DuckDBResource) -> dg.MaterializeResult:
    """Expected requests per borough for each of the next 7 days.

    A deliberately simple baseline: the average for that weekday over the
    last four weeks.
    """
    with duckdb.get_connection() as conn:
        conn.execute("create schema if not exists analytics")
        conn.execute(
            """
            create or replace table analytics.borough_request_forecast as
            with daily as (
                select created_date, borough, sum(requests) as requests
                from marts.fct_requests_daily
                where created_date > (select max(created_date) from marts.fct_requests_daily) - 28
                group by all
            ),
            by_weekday as (
                select borough, dayofweek(created_date) as weekday, avg(requests) as expected
                from daily
                group by all
            ),
            horizon as (
                select (max(created_date) + to_days(i::int))::date as forecast_date
                from daily, range(1, 8) t(i)
                group by i
            )
            select h.forecast_date, w.borough, round(w.expected)::int as expected_requests
            from horizon h
            join by_weekday w on w.weekday = dayofweek(h.forecast_date)
            order by 1, 2
            """
        )
        rows = conn.execute("select count(*) from analytics.borough_request_forecast").fetchone()[0]

    return dg.MaterializeResult(
        metadata={
            "dagster/row_count": rows,
            "dagster/column_lineage": dg.TableColumnLineage(
                deps_by_column={
                    "forecast_date": _from(FCT_REQUESTS_DAILY, "created_date"),
                    "borough": _from(FCT_REQUESTS_DAILY, "borough"),
                    "expected_requests": _from(FCT_REQUESTS_DAILY, "requests", "created_date"),
                }
            ),
        }
    )


@dg.asset(
    key=["exports", "agency_sla_report"],
    group_name="exports",
    owners=["team:ops-reporting"],
    deps=[AGENCY_SLA_BREACHES],
    kinds={"python", "csv"},
    automation_condition=policies.ROLLUP_ON_UPSTREAM_UPDATE,
    freshness_policy=policies.EXPORTS_DUE,
)
def agency_sla_report(duckdb: DuckDBResource) -> dg.MaterializeResult:
    """A CSV of agencies and their SLA status, synced to the ops team's tracker sheet."""
    path = DATA_DIR / "exports" / "agency_sla_report.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.get_connection() as conn:
        df = conn.execute(
            """
            select agency, agency_name, p90_hours_to_close, target_hours_p90, is_breaching
            from marts.agency_sla_breaches
            order by is_breaching desc, p90_hours_to_close desc
            """
        ).df()
    df.to_csv(path, index=False)

    return dg.MaterializeResult(
        metadata={
            "dagster/row_count": len(df),
            "dagster/uri": str(path),
            "breaching_agencies": int(df["is_breaching"].sum()),
            "dagster/column_lineage": dg.TableColumnLineage(
                deps_by_column={
                    c: _from(AGENCY_SLA_BREACHES, c)
                    for c in [
                        "agency",
                        "agency_name",
                        "p90_hours_to_close",
                        "target_hours_p90",
                        "is_breaching",
                    ]
                }
            ),
        }
    )
