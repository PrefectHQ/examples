import dagster as dg
from dagster_duckdb import DuckDBResource

from nyc_311_lineage.paths import DUCKDB_PATH


@dg.definitions
def resources() -> dg.Definitions:
    return dg.Definitions(
        resources={"duckdb": DuckDBResource(database=DUCKDB_PATH)},
        # DuckDB allows one writer at a time, so run steps one after another,
        # each in its own process. (In one process, the connection dbt opens
        # to read column metadata would clash with the DuckDBResource's.)
        executor=dg.multiprocess_executor.configured({"max_concurrent": 1}),
    )
