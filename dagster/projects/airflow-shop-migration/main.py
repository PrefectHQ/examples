"""Run the Airflow baseline, convert the shop DAGs and check both Dagster loads."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from replay import replay

ROOT = Path(__file__).resolve().parent
REVISION = "d42e0aedd1e6fea0b008436a2cbcf097296e52db"
SKILL = Path("plugins/dagster/skills/migrating-airflow-to-dagster")
DAGS = {"extract_orders", "ingest_orders", "transform_orders", "revenue_report"}


def fetch_scripts(repo: Path) -> Path:
    """Check out only the official converter at the version used by this example."""
    git = ["git", "-C", repo]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run(
        [
            *git,
            "fetch",
            "-q",
            "--depth=1",
            "https://github.com/dagster-io/skills.git",
            REVISION,
        ],
        check=True,
    )
    subprocess.run([*git, "checkout", REVISION, "--", SKILL], check=True)
    return repo / SKILL / "scripts"


def migrate(run: Path, scripts: Path) -> None:
    airflow = run / "airflow"
    airflow.mkdir()
    print("Running four Airflow DAGs in Docker Compose...", flush=True)
    log = run / "airflow.log"
    with log.open("w") as stream:
        result = subprocess.run(
            ["docker", "compose", "run", "--rm", "--build", "airflow"],
            cwd=ROOT,
            check=False,
            env={
                **os.environ,
                "AIRFLOW_UID": str(os.getuid()),
                "AIRFLOW_OUTPUT": str(airflow),
                "SKILL_SCRIPTS": str(scripts),
            },
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
    if result.returncode:
        print(log.read_text()[-3000:], file=sys.stderr)
        raise SystemExit(f"Airflow failed. Full log: {log}")

    ir = airflow / "ir.json"
    report = run / "conversion.json"
    if json.loads(ir.read_text())["import_errors"]:
        raise SystemExit(f"Airflow could not import the sample DAGs. See {ir}")
    # Give the converter its own project root for its generated files and tests.
    (run / "dg.toml").write_text(
        'directory_type = "project"\n[project]\nroot_module = "shop"\n'
    )
    print("Converting the Airflow DAGs to Dagster jobs...", flush=True)
    with (run / "conversion.log").open("w") as stream:
        subprocess.run(
            [
                sys.executable,
                scripts / "convert_ir.py",
                ir,
                "--source-root",
                f"/opt/airflow/dags={ROOT / 'dags'}",
                "--granularity",
                "task",
                "--out-dir",
                run / "shop/defs",
                "--report",
                report,
            ],
            check=True,
            stdout=stream,
        )
    results = json.loads(report.read_text())["dags"]
    if set(results) != DAGS or any(
        d["status"] != "converted" for d in results.values()
    ):
        raise SystemExit(f"Expected four converted DAGs. See {report}")
    (run / "shop/__init__.py").touch()
    (run / "shop/definitions.py").write_text(
        "from pathlib import Path\n"
        "import dagster as dg\n\n"
        "defs = dg.load_from_defs_folder(path_within_project=Path(__file__))\n"
    )
    print("All four DAGs converted.")


if __name__ == "__main__":
    workspace = ROOT / ".shop"
    workspace.mkdir(exist_ok=True)
    run = Path(mkdtemp(prefix="run-", dir=workspace))
    print(f"Working directory: {run.relative_to(ROOT)}", flush=True)
    with TemporaryDirectory(dir=workspace) as directory:
        migrate(run, fetch_scripts(Path(directory)))
    replay(run)
    print("\nTo simulate the $399 refund mismatch, run:")
    print(
        f"uv run --locked python compare.py {run.relative_to(ROOT)} --simulate-refund"
    )
