from pathlib import Path

from dagster import definitions, load_from_defs_folder

# Sets DUCKDB_PATH before the dbt component loads, so dbt and the Python
# assets share one warehouse file.
from nyc_311_lineage import paths  # noqa: F401


@definitions
def defs():
    return load_from_defs_folder(path_within_project=Path(__file__).parent)
