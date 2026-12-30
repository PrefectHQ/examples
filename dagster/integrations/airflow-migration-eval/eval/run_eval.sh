#!/usr/bin/env bash
# Convert the nine-DAG estate with the migrating-airflow-to-dagster skill, run both versions for the
# same day and diff what they wrote. Needs Docker, uv and a checkout of the skill:
#   SKILL_DIR=/path/to/skills/plugins/dagster/skills/migrating-airflow-to-dagster ./run_eval.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; APP="$HERE/estate"
SKILL="${SKILL_DIR:?set SKILL_DIR to the migrating-airflow-to-dagster skill folder}"; S="$SKILL/scripts"
export WORK="${WORK:-$HERE/work}"; mkdir -p "$WORK/results"; cd "$WORK"
step() { printf '\n### %s\n' "$*"; }

step "Build the Airflow 2.11.0 image and environments"
docker build -q -t shop-airflow-messy:2.11.0 "$APP" >/dev/null
[ -d .venv-tools ] || { uv venv -q -p 3.12 .venv-tools && uv pip install -q -p .venv-tools/bin/python pyyaml jinja2 croniter; }
[ -d .venv-airflow ] || { uv venv -q -p 3.12 .venv-airflow && uv pip install -q -p .venv-airflow/bin/python "apache-airflow==2.11.0" \
  -r "$APP/requirements.txt" --constraint https://raw.githubusercontent.com/apache/airflow/constraints-2.11.0/constraints-3.12.txt; }
PY="$WORK/.venv-tools/bin/python"

step "Inventory and extract what Airflow builds"
"$PY" "$S/inventory.py" "$APP" --out manifest.json
"$HERE/run_in_airflow.sh" "$S/airflow_ir.py" "$APP/dags" --out ir.json 2>/dev/null | tail -1
EXTRA_PYTHONPATH="$APP/dags:$APP/plugins" "$HERE/run_in_airflow.sh" "$S/airflow_truth.py" "$APP/dags" --out truth.json 2>/dev/null | tail -1
"$PY" "$S/reconcile.py" manifest.json truth.json --out manifest.json

step "Convert into a new Dagster project"
# Use the same Python as Airflow: the converter pins packages to the versions Airflow ran with.
rm -rf shop_dagster && UV_PYTHON=3.12 uvx create-dagster@latest project shop_dagster --uv-sync >/dev/null
"$PY" "$S/convert_ir.py" ir.json --out-dir shop_dagster/src/shop_dagster/defs --report report.json | tail -3
uv pip install -q -p shop_dagster/.venv/bin/python -r shop_dagster/src/shop_dagster/converted_requirements.txt jinja2 croniter pytest
cp -R "$APP/dags/include" shop_dagster/src/
"$PY" "$S/apply_conversion.py" manifest.json ir.json report.json --out manifest.json

step "The skill's gates and generated tests"
"$PY" "$S/validate_defs.py" shop_dagster --manifest manifest.json --advance | tee results/validate_defs.txt | tail -2
"$PY" "$S/status.py" summary manifest.json > results/status.txt || echo "status: units still need a human (expected)"
(cd shop_dagster && .venv/bin/python -m pytest -q tests | tail -1 | tee ../results/pytest.txt)

step "Run both sides for the same day and diff the outputs"
"$HERE/run_airflow_side.sh" "$WORK/.venv-airflow/bin/airflow" "$WORK/out_airflow" > results/airflow-side.txt
(cd shop_dagster && .venv/bin/python "$HERE/run_dagster_side.py" "$WORK/out_dagster" > ../results/dagster-side.txt 2>&1)
shop_dagster/.venv/bin/python "$HERE/compare_outputs.py" out_airflow out_dagster | tee results/compare-outputs.txt
