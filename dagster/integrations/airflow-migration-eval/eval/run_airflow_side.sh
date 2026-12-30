#!/usr/bin/env bash
# Airflow 2.11.0 side: `airflow dags test` for the 2026-12-01 logical date, with Variables and
# Connections in a SQLite metadata database under OUT_DIR/home. Usage: run_airflow_side.sh AIRFLOW_BIN OUT_DIR
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; APP="$HERE/estate"; AF="$1"; OUT="$2"
rm -rf "$OUT" && mkdir -p "$OUT"/{landing,reports,exports,home}
# Always use the demo's own SQLite metadata database, never one configured in the caller's environment.
unset AIRFLOW__DATABASE__SQL_ALCHEMY_CONN_CMD AIRFLOW__DATABASE__SQL_ALCHEMY_CONN_SECRET \
  AIRFLOW__CORE__SQL_ALCHEMY_CONN AIRFLOW__CORE__SQL_ALCHEMY_CONN_CMD AIRFLOW__CORE__SQL_ALCHEMY_CONN_SECRET
DB="sqlite:///$OUT/home/airflow.db"
export AIRFLOW_HOME="$OUT/home" AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$DB" \
  AIRFLOW__CORE__DAGS_FOLDER="$APP/dags" AIRFLOW__CORE__LOAD_EXAMPLES=False PYTHONPATH="$APP/plugins"
got="$("$AF" config get-value database sql_alchemy_conn 2>/dev/null | tail -1)"
if [ "$got" != "$DB" ]; then
  echo "refusing to run: Airflow would use '$got', not the demo database $DB" >&2
  exit 2
fi
"$AF" db migrate >/dev/null 2>&1
"$AF" variables set landing_dir "$OUT/landing" >/dev/null
"$AF" variables set report_dir "$OUT/reports" >/dev/null
"$AF" variables set export_dir "$OUT/exports" >/dev/null
"$AF" variables set revenue_alert_threshold 20000 >/dev/null
"$AF" variables set export_regions '["eu", "us", "apac"]' >/dev/null
"$AF" connections add landing_fs --conn-type fs --conn-extra "{\"path\": \"$OUT/landing\"}" >/dev/null
"$AF" connections add warehouse_duckdb --conn-type generic --conn-host "$OUT/warehouse.duckdb" >/dev/null
"$AF" connections add reporting_sqlite --conn-type sqlite --conn-host "$OUT/reporting.db" >/dev/null
for d in extract_orders ingest_orders daily_sql_report region_fanout export_orders_eu export_orders_us; do
  echo "== $d 2026-12-01"
  "$AF" dags test "$d" 2026-12-01 2>&1 | grep -E "Marking task as|DagRun Finished" | sed -E 's/^\[[^]]*\] //' | cut -c1-200
done
# Asset-triggered DAGs run after their producers, with today's logical date on both sides.
for d in transform_orders revenue_report warehouse_audit; do
  echo "== $d (asset-triggered)"
  "$AF" dags test "$d" 2>&1 | grep -E "Marking task as|DagRun Finished" | sed -E 's/^\[[^]]*\] //' | cut -c1-200
done
