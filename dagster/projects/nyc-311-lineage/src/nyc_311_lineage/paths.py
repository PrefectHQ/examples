"""Where the example keeps its warehouse.

Everything lands in one DuckDB database. Setting DUCKDB_PATH here means the
dbt subprocess (see dbt_project/profiles.yml) and the Python assets always
write to the same one, wherever you run `dg` from.

Locally that's a file under data/. Set DUCKDB_PATH=md:nyc_311 and
MOTHERDUCK_TOKEN to use MotherDuck instead, which is how the hosted
deployment keeps its tables between runs: each Serverless run starts on a
fresh disk.
"""

import os
import sys
from pathlib import Path


def _find_project_root() -> Path:
    """The folder that holds dbt_project/.

    Locally it's two levels above this file. In a hosted Serverless deploy
    the package is installed into site-packages, and the project folder is
    shipped next to it as working_directory/root, which is also the working
    directory.
    """
    candidates = [Path(__file__).resolve().parents[2], Path.cwd()]
    candidates += [Path(p) / "working_directory" / "root" for p in sys.path if p]
    for candidate in candidates:
        if (candidate / "dbt_project" / "dbt_project.yml").exists():
            return candidate
    raise FileNotFoundError(f"No dbt_project/ in any of: {[str(c) for c in candidates[:3]]}")


PROJECT_ROOT = _find_project_root()
DBT_PROJECT_DIR = PROJECT_ROOT / "dbt_project"
DATA_DIR = PROJECT_ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

DUCKDB_PATH = os.environ.setdefault("DUCKDB_PATH", str(DATA_DIR / "nyc_311.duckdb"))
