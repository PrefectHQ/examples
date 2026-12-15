"""Load the project and print what a broken 311 table would affect.

    uv run python main.py

This is the example's offline smoke test, and what CI runs. It needs no
network and no warehouse: it parses the dbt project, loads every Dagster
definition, and resolves the asset-level blast radius of
`raw/service_requests` from the asset graph alone. To load real data and walk
column lineage, follow the README.
"""

import subprocess
import sys

import dagster as dg

from nyc_311_lineage.paths import DBT_PROJECT_DIR

SOURCE = dg.AssetKey(["raw", "service_requests"])


def main() -> None:
    # The dbt components read dbt's manifest; build it if this is a fresh checkout.
    subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt.cli.main",
            "parse",
            "--project-dir",
            str(DBT_PROJECT_DIR),
            "--profiles-dir",
            str(DBT_PROJECT_DIR),
            "--quiet",
        ],
        check=True,
    )

    from nyc_311_lineage.definitions import defs

    graph = defs().resolve_asset_graph()
    downstream = dg.AssetSelection.assets(SOURCE).downstream().resolve(graph) - {SOURCE}
    print(f"{len(graph.get_all_asset_keys())} assets loaded.")
    print(f"If {SOURCE.to_user_string()} breaks, {len(downstream)} assets are downstream:")
    for key in sorted(downstream, key=lambda k: k.to_user_string()):
        print(f"  {key.to_user_string()}")


if __name__ == "__main__":
    main()
