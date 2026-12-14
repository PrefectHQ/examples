"""A reusable component that loads a NYC Open Data (Socrata) dataset into DuckDB.

Each `defs.yaml` that uses it declares one raw table: which dataset to read,
which columns to keep, which external asset it comes from, and which
data-quality checks guard it. Lineage comes from the declaration: the asset
depends on the external source asset, and dbt sources point at its key.

A dataset with a `date_column` is partitioned by day. A run loads one day,
or a range of days for a backfill, checks it, and replaces only those days
in the table.
"""

import io
import os
import re
import time
from datetime import timedelta

import dagster as dg
import pandas as pd
import requests
from dagster_duckdb import DuckDBResource
from pydantic import Field, field_validator

from nyc_311_lineage import incidents, policies

# Schema, table and column names go into DuckDB and SoQL queries unquoted, so
# they must be plain identifiers.
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DATASET_ID = re.compile(r"[a-z0-9]{4}-[a-z0-9]{4}")
_HOSTNAME = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


class RowCheck(dg.Model):
    """A check that fails when too many rows match `failing_rows`."""

    name: str
    description: str
    failing_rows: str = Field(
        description=(
            "A DuckDB SQL condition that matches bad rows. It runs as written, "
            "so it must come from the project's own defs.yaml."
        )
    )
    max_failing_pct: float = Field(
        default=0.0,
        description="Percent of rows allowed to match. Public data is rarely perfect.",
    )
    blocking: bool = Field(
        default=False,
        description="Stop downstream assets in the same run when this check fails.",
    )


class SocrataDatasetComponent(dg.Component, dg.Model, dg.Resolvable):
    """Load a Socrata dataset into a DuckDB table, with row-level checks."""

    asset_key: str = Field(
        description='Key of the asset to create, such as "raw/service_requests".'
    )
    dataset_id: str = Field(description="The Socrata four-by-four id, such as erm2-nwe9.")
    domain: str = "data.cityofnewyork.us"
    columns: list[str]
    date_column: str | None = Field(
        default=None,
        description="Partition the table by day on this column, one day per run.",
    )
    where: str | None = Field(default=None, description="An extra SoQL filter.")
    page_size: int = 25_000
    description: str | None = None
    group_name: str = "ingest"
    owners: list[str] = Field(default_factory=list)
    upstream: list[str] = Field(
        default_factory=list,
        description="Keys of the external assets this dataset is read from.",
    )
    checks: list[RowCheck] = Field(default_factory=list)

    @field_validator("asset_key")
    @classmethod
    def _check_asset_key(cls, value: str) -> str:
        path = dg.AssetKey.from_user_string(value).path
        if not all(_IDENTIFIER.fullmatch(part) for part in path):
            raise ValueError(f"asset_key parts must be SQL identifiers, got {value!r}")
        return value

    @field_validator("dataset_id")
    @classmethod
    def _check_dataset_id(cls, value: str) -> str:
        if not _DATASET_ID.fullmatch(value):
            raise ValueError(f"dataset_id must look like erm2-nwe9, got {value!r}")
        return value

    @field_validator("domain")
    @classmethod
    def _check_domain(cls, value: str) -> str:
        if not _HOSTNAME.fullmatch(value):
            raise ValueError(f"domain must be a hostname, got {value!r}")
        return value

    @field_validator("columns")
    @classmethod
    def _check_columns(cls, value: list[str]) -> list[str]:
        if bad := [c for c in value if not _IDENTIFIER.fullmatch(c)]:
            raise ValueError(f"columns must be SQL identifiers, got {bad}")
        return value

    @field_validator("date_column")
    @classmethod
    def _check_date_column(cls, value: str | None) -> str | None:
        if value is not None and not _IDENTIFIER.fullmatch(value):
            raise ValueError(f"date_column must be a SQL identifier, got {value!r}")
        return value

    @property
    def key(self) -> dg.AssetKey:
        return dg.AssetKey.from_user_string(self.asset_key)

    @property
    def table(self) -> str:
        # raw/service_requests -> raw.service_requests
        return ".".join(self.key.path)

    def build_defs(self, context: dg.ComponentLoadContext) -> dg.Definitions:
        component = self
        source_url = f"https://{self.domain}/resource/{self.dataset_id}"
        partitioned = self.date_column is not None

        @dg.asset(
            key=self.key,
            description=self.description,
            group_name=self.group_name,
            owners=self.owners,
            deps=[dg.AssetKey.from_user_string(k) for k in self.upstream],
            kinds={"python", "duckdb"},
            partitions_def=policies.DAILY if partitioned else None,
            tags={"daily": ""} if partitioned else None,
            # Backfill a range of days in one run and one API query.
            backfill_policy=dg.BackfillPolicy.single_run() if partitioned else None,
            automation_condition=policies.INGEST_DAILY_AT_6AM if partitioned else None,
            freshness_policy=policies.RAW_DUE if partitioned else None,
            # A public API has bad minutes. Retry the whole step before failing the run.
            retry_policy=dg.RetryPolicy(max_retries=2, delay=30),
            metadata={
                "dagster/table_name": self.table,
                "source_url": dg.MetadataValue.url(f"https://{self.domain}/d/{self.dataset_id}"),
                "dagster/column_schema": dg.TableSchema(
                    columns=[dg.TableColumn(name=c, type="varchar") for c in self.columns]
                ),
            },
            check_specs=[
                dg.AssetCheckSpec(
                    name=c.name,
                    asset=self.key,
                    description=c.description,
                    blocking=c.blocking,
                )
                for c in self.checks
            ],
        )
        def _asset(context: dg.AssetExecutionContext, duckdb: DuckDBResource):
            window = context.partition_time_window if partitioned else None
            days = None
            if window:
                first, last = window.start, window.end - timedelta(days=1)
                days = f"{first:%Y-%m-%d}" + (f" to {last:%Y-%m-%d}" if last > first else "")
            df = component._fetch(context, source_url, window)
            df, dropped = incidents.apply(component.key.path[-1], df, context.run.tags)
            # Keep every raw column as text, even on a day it's all null.
            df = df.astype("string")
            if dropped:
                context.log.warning(
                    f"Simulated upstream incident: blanked {sorted(dropped)} in {component.table}."
                )

            # Write, audit, publish: check the new rows before they replace
            # anything, so a failed blocking check leaves the last good data
            # in place and the partition unmaterialized for everything
            # downstream.
            schema, name = component.key.path[0], component.key.path[-1]
            blocked: list[str] = []
            with duckdb.get_connection() as conn:
                conn.register("incoming", df)
                for check in component.checks:
                    bad = conn.execute(
                        f"select count(*) from incoming where {check.failing_rows}"
                    ).fetchone()[0]
                    failing_pct = round(100 * bad / max(len(df), 1), 3)
                    passed = failing_pct <= check.max_failing_pct
                    if not passed and check.blocking:
                        blocked.append(check.name)
                    yield dg.AssetCheckResult(
                        check_name=check.name,
                        passed=passed,
                        severity=dg.AssetCheckSeverity.ERROR,
                        metadata={
                            "failing_rows": bad,
                            "failing_pct": failing_pct,
                            "max_failing_pct": check.max_failing_pct,
                            "condition": check.failing_rows,
                        },
                    )

                if blocked:
                    raise dg.Failure(
                        description=(
                            f"Blocking checks failed: {', '.join(blocked)}. "
                            f"{component.table} was not updated"
                            + (f" for {days}." if days else ".")
                        ),
                        # Retrying won't fix the data.
                        allow_retries=False,
                    )

                conn.execute(f"create schema if not exists {schema}")
                if window is None:
                    conn.execute(
                        f"create or replace table {schema}.{name} as select * from incoming"
                    )
                else:
                    # Replace just these days. `partition_date` lets
                    # downstream models read a day without parsing timestamps.
                    conn.execute(
                        f"create or replace temp view incoming_days as select *, "
                        f"try_cast({component.date_column} as timestamp)::date as partition_date "
                        "from incoming"
                    )
                    conn.execute(
                        f"create table if not exists {schema}.{name} as "
                        "select * from incoming_days limit 0"
                    )
                    start, end = f"{window.start:%Y-%m-%d}", f"{window.end:%Y-%m-%d}"
                    conn.execute("begin")
                    conn.execute(
                        f"delete from {schema}.{name} "
                        "where partition_date >= ?::date and partition_date < ?::date",
                        [start, end],
                    )
                    conn.execute(f"insert into {schema}.{name} by name select * from incoming_days")
                    conn.execute("commit")
                conn.unregister("incoming")

            yield dg.MaterializeResult(
                metadata={
                    "dagster/row_count": len(df),
                    "simulated_incident": ", ".join(sorted(dropped)) or "none",
                }
            )

        return dg.Definitions(assets=[_asset])

    def _fetch(
        self, context: dg.AssetExecutionContext, source_url: str, window: dg.TimeWindow | None
    ) -> pd.DataFrame:
        filters: list[str] = []
        if self.date_column and window:
            # Socrata timestamps are New York local time, like the partitions.
            filters.append(f"{self.date_column} >= '{window.start:%Y-%m-%dT%H:%M:%S}'")
            filters.append(f"{self.date_column} < '{window.end:%Y-%m-%dT%H:%M:%S}'")
        if self.where:
            filters.append(f"({self.where})")

        params = {"$select": ",".join(self.columns), "$limit": self.page_size}
        if filters:
            params["$where"] = " AND ".join(filters)
        # A stable order makes paging with $offset safe.
        params["$order"] = ":id"

        pages: list[pd.DataFrame] = []
        offset = 0
        while True:
            text = _get_with_retries(source_url + ".csv", {**params, "$offset": offset})
            page = pd.read_csv(io.StringIO(text), dtype=str)
            pages.append(page)
            context.log.info(
                f"Fetched {len(page):,} rows from {self.dataset_id} at offset {offset:,}"
            )
            if len(page) < self.page_size:
                break
            offset += self.page_size

        df = pd.concat(pages, ignore_index=True)
        # Columns that are empty on every row can be missing from the CSV.
        return df.reindex(columns=self.columns)


def _get_with_retries(url: str, params: dict, attempts: int = 6) -> str:
    # NYC Open Data sometimes answers 503 or drops the connection under load.
    # Back off and retry both. An app token (free, optional) gets you a
    # higher rate limit: https://data.cityofnewyork.us/profile/edit/developer_settings
    headers = {}
    if token := os.environ.get("SOCRATA_APP_TOKEN"):
        headers["X-App-Token"] = token
    for attempt in range(attempts):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=180)
        except requests.exceptions.RequestException:
            if attempt == attempts - 1:
                raise
        else:
            if response.status_code < 500 or attempt == attempts - 1:
                response.raise_for_status()
                return response.text
        time.sleep(2**attempt)
    raise AssertionError("unreachable")
