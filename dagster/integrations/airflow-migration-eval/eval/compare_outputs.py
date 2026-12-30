"""Compare what Airflow and Dagster wrote for the same day: files, DuckDB tables and SQLite tables.

Usage: python compare_outputs.py AIRFLOW_OUT DAGSTER_OUT
Exits 1 if anything differs. alerts.jsonl lines are compared without their run_id, which is
different on every run by design.
"""

import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

import duckdb

A, G = Path(sys.argv[1]), Path(sys.argv[2])
diffs = 0

# A difference we understand and do not count. `airflow dags test` creates a manual run, whose data
# interval starts and ends at the logical date, so Airflow renders next_ds as 2026-12-01. A scheduled
# Airflow run of the same DAG renders 2026-12-02, which is what Dagster writes.
KNOWN = {
    "sqlite run_windows": "next_ds from a manual `airflow dags test` run; a scheduled Airflow run writes 2026-12-02 like Dagster",
}


def report(same: bool, label: str, a=None, g=None) -> None:
    global diffs
    known = next((why for key, why in KNOWN.items() if label.startswith(key)), None)
    if not same and known:
        print(
            f"KNOWN {label}\n   {known}\n   airflow: {str(a)[:300]}\n   dagster: {str(g)[:300]}"
        )
        return
    diffs += not same
    print(f"{'same' if same else 'DIFF'}  {label}")
    if not same:
        print(f"   airflow: {str(a)[:300]}\n   dagster: {str(g)[:300]}")


def files(root: Path) -> list[str]:
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file()
        and "home" not in p.parts
        and p.suffix in (".csv", ".json", ".jsonl")
    )


def normalized(path: Path):
    text = path.read_text()
    if path.suffix == ".json":
        data = json.loads(text)
        # Each side has its own warehouse path. Everything else must match.
        data.pop("warehouse", None)
        if isinstance(data.get("config"), dict):
            data["config"].pop("conn_host", None)
        return data
    if path.suffix == ".jsonl":
        lines = [json.loads(line) for line in text.splitlines() if line.strip()]
        for line in lines:
            line.pop("run_id", None)
        return lines
    return text


fa, fg = files(A), files(G)
report(
    set(fa) == set(fg),
    "same set of files",
    sorted(set(fa) - set(fg)),
    sorted(set(fg) - set(fa)),
)
for f in sorted(set(fa) & set(fg)):
    a, g = normalized(A / f), normalized(G / f)
    report(a == g, f, a, g)


def duck(p: Path) -> dict:
    with duckdb.connect(str(p), read_only=True) as c:
        tables = c.execute(
            "select table_schema, table_name from information_schema.tables order by 1, 2"
        ).fetchall()
        return {
            f"{s}.{t}": c.execute(f'select * from "{s}"."{t}" order by all').fetchall()
            for s, t in tables
        }


da, dg = duck(A / "warehouse.duckdb"), duck(G / "warehouse.duckdb")
for t in sorted(set(da) | set(dg)):
    report(
        da.get(t) == dg.get(t),
        f"duckdb {t}: {len(da.get(t, []))} vs {len(dg.get(t, []))} rows",
        da.get(t),
        dg.get(t),
    )


def lite(p: Path) -> dict:
    with closing(sqlite3.connect(p)) as c:
        tables = c.execute(
            "select name from sqlite_master where type='table'"
        ).fetchall()
        return {t: c.execute(f'select * from "{t}"').fetchall() for (t,) in tables}


la, lg = lite(A / "reporting.db"), lite(G / "reporting.db")
for t in sorted(set(la) | set(lg)):
    # Same-day rows can arrive in any order, so compare them as multisets.
    same = Counter(la.get(t, [])) == Counter(lg.get(t, []))
    report(
        same,
        f"sqlite {t}: {len(la.get(t, []))} vs {len(lg.get(t, []))} rows",
        la.get(t),
        lg.get(t),
    )

print(f"\n{diffs} difference(s)")
sys.exit(1 if diffs else 0)
