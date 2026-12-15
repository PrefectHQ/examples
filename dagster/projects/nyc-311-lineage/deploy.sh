#!/usr/bin/env bash
# Deploy this project to hosted Dagster (Serverless) from a clean copy.
#
# The Serverless build packages the whole project folder. Deploying from a
# copy without the gitignored files keeps .env (and the MotherDuck token in
# it), the local warehouse in data/ and the local run history out of the
# upload. Extra arguments go to `dg plus deploy`.
set -euo pipefail
cd "$(dirname "$0")"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
# The code location is named after the folder, so keep the project's name.
build="$tmp/$(basename "$PWD")"
mkdir "$build"
rsync -a --exclude .git --filter=':- .gitignore' ./ "$build/"

cd "$build"
# Ship dbt's manifest. The components cache theirs in a gitignored folder,
# and without it they read dbt_project/target/manifest.json.
uv run dbt parse --project-dir dbt_project --profiles-dir dbt_project --quiet
# The copy has no .git, so say which deployment to update instead of
# letting dg infer a branch deployment from git.
# The Serverless build packages dependencies with pex.
uv run --with pex dg plus deploy --agent-type serverless --deployment-type full \
  --build-strategy python-executable --python-version 3.13 "$@"
