"""Compare what Airflow and Dagster wrote for the same day: files, DuckDB tables and SQLite tables.

Usage: python compare_outputs.py AIRFLOW_OUT DAGSTER_OUT
Exits 1 if anything differs. alerts.jsonl lines are compared without their run_id, which is
different on every run by design, and one known next_ds value is allowed (see KNOWN_NEXT_DS).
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

# The one difference we understand and allow. `airflow dags test` creates a manual run, which renders
# next_ds equal to ds (2026-12-01). A scheduled Airflow run of the same DAG renders 2026-12-02, which is
# what Dagster writes (see results/airflow-scheduled-run.txt). We rewrite exactly that value in exactly
# that column of Airflow's run_windows rows, then compare as usual: a missing table, a missing row or
# any other changed value is still a difference.
KNOWN_NEXT_DS = ("run_windows", "next_ds", "2026-12-01", "2026-12-02")
known_applied = 0


def report(same: bool, label: str, a=None, g=None) -> None:
    global diffs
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
        out = {}
        for (t,) in tables:
            cur = c.execute(f'select * from "{t}"')
            out[t] = ([d[0] for d in cur.description], cur.fetchall())
        return out


def allow_known_next_ds(tables: dict) -> None:
    """Rewrite Airflow's manual-run next_ds to the scheduled value, and nothing else."""
    global known_applied
    table, column, manual, scheduled = KNOWN_NEXT_DS
    if table not in tables or column not in tables[table][0]:
        return
    cols, rows = tables[table]
    i = cols.index(column)
    fixed = []
    for row in rows:
        if row[i] == manual:
            row = row[:i] + (scheduled,) + row[i + 1 :]
            known_applied += 1
        fixed.append(row)
    tables[table] = (cols, fixed)


la, lg = lite(A / "reporting.db"), lite(G / "reporting.db")
allow_known_next_ds(la)
for t in sorted(set(la) | set(lg)):
    ca, ra = la.get(t, (None, []))
    cg, rg = lg.get(t, (None, []))
    # Same-day rows can arrive in any order, so compare them as multisets.
    same = t in la and t in lg and ca == cg and Counter(ra) == Counter(rg)
    report(same, f"sqlite {t}: {len(ra)} vs {len(rg)} rows", ra, rg)

if known_applied:
    print()
    print(
        f"KNOWN  sqlite {KNOWN_NEXT_DS[0]}.{KNOWN_NEXT_DS[1]}: rewrote {known_applied} Airflow value(s) "
        f"{KNOWN_NEXT_DS[2]} -> {KNOWN_NEXT_DS[3]} (manual `airflow dags test` run)"
    )
print(f"\n{diffs} difference(s)")
sys.exit(1 if diffs else 0)
