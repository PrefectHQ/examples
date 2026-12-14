"""Simulate an upstream schema change, for the walkthrough.

NYC Open Data is a live public source, so we can't break it on demand.
Instead, name one or more ``<table>.<column>`` pairs (comma-separated) and
the ingestion step blanks those columns, as if the publisher had stopped
populating them. Name them either way:

- As a run tag, which works from the Dagster UI, hosted or local: launch
  the run with the tag ``simulate_upstream_incident=service_requests.closed_date``.
  Only that run is affected.
- As an environment variable, for the CLI:

      SIMULATE_UPSTREAM_INCIDENT=service_requests.closed_date dg launch --assets ... --partition ...

  Every partition loaded while it is set comes in broken.

Name ``<table>:outage`` instead (``weather_daily:outage``) and the source
API is down: the load fails with an HTTP 503 after its retries. The outage
lasts only for the run that names it. A re-execution of that run, which
inherits its tags, sees the API back up, so "re-execute from failure"
recovers it the way it would after a real outage.

Nothing else in the project knows about this module.
"""

import os
from collections.abc import Mapping

import pandas as pd
import requests

RUN_TAG = "simulate_upstream_incident"
ENV_VAR = "SIMULATE_UPSTREAM_INCIDENT"


def _entries(run_tags: Mapping[str, str] | None) -> list[str]:
    specs = [(run_tags or {}).get(RUN_TAG, ""), os.environ.get(ENV_VAR, "")]
    return [e.strip() for spec in specs for e in spec.split(",") if e.strip()]


def dropped_columns(table: str, run_tags: Mapping[str, str] | None = None) -> set[str]:
    return {e.split(".", 1)[1] for e in _entries(run_tags) if e.startswith(f"{table}.")}


def raise_if_outage(
    table: str, url: str, run_tags: Mapping[str, str] | None, parent_run_id: str | None
) -> None:
    """Fail like the source API would during an outage, except on a re-execution."""
    if f"{table}:outage" in _entries(run_tags) and parent_run_id is None:
        response = requests.Response()
        response.status_code = 503
        response.reason = "Service Unavailable"
        response.url = url
        response.raise_for_status()


def apply(
    table: str, df: pd.DataFrame, run_tags: Mapping[str, str] | None = None
) -> tuple[pd.DataFrame, set[str]]:
    dropped = dropped_columns(table, run_tags) & set(df.columns)
    for column in dropped:
        df[column] = None
    return df, dropped
