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

Nothing else in the project knows about this module.
"""

import os
from collections.abc import Mapping

import pandas as pd

RUN_TAG = "simulate_upstream_incident"
ENV_VAR = "SIMULATE_UPSTREAM_INCIDENT"


def dropped_columns(table: str, run_tags: Mapping[str, str] | None = None) -> set[str]:
    specs = [(run_tags or {}).get(RUN_TAG, ""), os.environ.get(ENV_VAR, "")]
    entries = [e.strip() for spec in specs for e in spec.split(",") if e.strip()]
    return {e.split(".", 1)[1] for e in entries if e.startswith(f"{table}.")}


def apply(
    table: str, df: pd.DataFrame, run_tags: Mapping[str, str] | None = None
) -> tuple[pd.DataFrame, set[str]]:
    dropped = dropped_columns(table, run_tags) & set(df.columns)
    for column in dropped:
        df[column] = None
    return df, dropped
