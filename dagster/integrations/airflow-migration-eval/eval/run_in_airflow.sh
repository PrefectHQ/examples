#!/usr/bin/env bash
# Run a skill script inside the estate's own Airflow 2.11.0 image, with no database and no network.
# The estate and the work folder are mounted at their host paths, so paths recorded in the IR stay
# valid when convert_ir.py reads it on the host.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; APP="$HERE/estate"; WORK="${WORK:?set WORK}"
SKILL="${SKILL_DIR:?set SKILL_DIR to the migrating-airflow-to-dagster skill folder}"
docker run --rm --network none \
  -e AIRFLOW__CORE__LOAD_EXAMPLES=False -e AIRFLOW__CORE__DAGS_FOLDER="$APP/dags" -e PYTHONPATH="${EXTRA_PYTHONPATH:-}" \
  -v "$APP/dags:$APP/dags:ro" -v "$APP/plugins:$APP/plugins:ro" \
  -v "$SKILL:$SKILL:ro" -v "$WORK:$WORK" -w "$WORK" \
  --entrypoint python shop-airflow-messy:2.11.0 "$@"
