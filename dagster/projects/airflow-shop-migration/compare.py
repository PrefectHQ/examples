"""Compare the November 24 shop orders, including duplicate rows, without writing either DB."""

import argparse
from pathlib import Path

import duckdb

DAY = "2026-11-24"
COLUMNS = "order_id, customer_id, sku, product_name, quantity, unit_price, status, ordered_at, order_date"


def compare(baseline: Path, candidate: Path, simulate_refund: bool = False) -> bool:
    """Return True only if both loads have 250 unique orders and all nine values match."""
    try:
        if baseline.samefile(candidate):
            print("Use separate databases for the Airflow and Dagster loads.")
            return False
        with duckdb.connect() as db:
            db.execute("ATTACH ? AS af (READ_ONLY)", [str(baseline)])
            db.execute("ATTACH ? AS dg (READ_ONLY)", [str(candidate)])
            for name, source in (("baseline", "af"), ("candidate", "dg")):
                db.execute(f"""
                    CREATE TEMP VIEW {name} AS
                    SELECT {COLUMNS} FROM {source}.raw.orders WHERE order_date = '{DAY}'
                """)

            # Only change the query result. The saved Dagster order stays refunded.
            if simulate_refund:
                db.execute("""
                    CREATE TEMP VIEW simulated AS
                    SELECT * REPLACE (
                      CASE WHEN order_id = '20261124-00033' THEN 'paid' ELSE status END AS status
                    ) FROM candidate
                """)
            result = "simulated" if simulate_refund else "candidate"
            complete = True
            for label, view in (("Airflow", "baseline"), ("Dagster", result)):
                count, ids = db.execute(
                    f"SELECT count(*), count(DISTINCT order_id) FROM {view}"
                ).fetchone()
                print(f"{label}: {count} rows, {ids} distinct order IDs")
                if count != 250 or ids != 250:
                    complete = False

            # Each direction retains extra copies that a plain EXCEPT would discard.
            differences = db.execute(f"""
                WITH missing AS (SELECT * FROM baseline EXCEPT ALL SELECT * FROM {result}),
                     extra AS (SELECT * FROM {result} EXCEPT ALL SELECT * FROM baseline)
                SELECT 'missing' AS difference, * FROM missing
                UNION ALL
                SELECT 'extra' AS difference, * FROM extra
                ORDER BY order_id, difference DESC
            """).fetchall()
    except (OSError, duckdb.Error) as error:
        print(f"Cannot compare the two loads: {error}")
        return False

    if not complete:
        print(f"Expected 250 rows with 250 distinct order IDs on each side for {DAY}.")
    if differences:
        print("First five differences" if len(differences) > 5 else "Differences")
        for side, *row in differences[:5]:
            print(f"Dagster ({side}):", *row)
    if complete and not differences:
        print(f"All nine columns match for all 250 orders on {DAY}.")
        return True
    return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Run directory printed by main.py")
    parser.add_argument(
        "--simulate-refund",
        action="store_true",
        help="Treat the refunded $399 tent as paid in the Dagster query.",
    )
    args = parser.parse_args()
    matched = compare(
        args.run / "airflow/warehouse.duckdb",
        args.run / "dagster/warehouse.duckdb",
        args.simulate_refund,
    )
    raise SystemExit(0 if matched else 1)
