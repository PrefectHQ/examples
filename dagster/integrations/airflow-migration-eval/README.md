# Check what an AI conversion from Airflow to Dagster kept

Python 3.11 or 3.12, Dagster 1.13.35 and [uv](https://docs.astral.sh/uv/). The full eval also needs
Docker and a checkout of [dagster-io/skills](https://github.com/dagster-io/skills).

We converted nine Airflow 2.11 DAGs (30 tasks) with the
[migrating-airflow-to-dagster](https://github.com/dagster-io/skills/tree/release-stable/plugins/dagster/skills/migrating-airflow-to-dagster)
skill from the `release-stable` branch, ran both versions for the same day and diffed every file and
table they wrote. Everything matched. Then we made a task fail on purpose and found the one thing a
diff of outputs can't show: Dagster recorded the failed task as a success.

This folder holds the converted project exactly as the converter wrote it, the one file we added by
hand, a test that reproduces the failure, and the harness that runs the whole comparison.

## See the failure Dagster records as a success

The `warehouse_audit` DAG probes an optional partner feed. When the feed is missing, the probe fails,
an `on_failure_callback` appends a line to `alerts.jsonl`, and `publish_audit` still runs because its
trigger rule is `all_done`. From the repository root:

```sh
cd dagster/integrations/airflow-migration-eval
uv run --locked python main.py
```

```text
Run succeeded:                True
Audit published (all_done):   True
Converted callback alerted:   probe_partner_feed
Dagster step status:          STEP_SUCCESS
partner_feed_delivered check: FAILED
```

The converter keeps both Airflow behaviors: the audit publishes and the callback writes its alert. To
do that, it catches the probe's error and passes a "failed" value to the next task, which applies the
trigger rule itself. The run succeeds, as the Airflow DAG run does, because both decide a run's state
from its last task. But Dagster also records the probe as a step that succeeded, where Airflow marks the
task failed ([`airflow-warehouse-audit-states.txt`](eval/results/airflow-warehouse-audit-states.txt)).
An op failure hook or an alert on failed steps would stay quiet.

[`warehouse_audit_checks.py`](src/shop_dagster/defs/warehouse_audit_checks.py) is the fix. The
converted step records `airflow/state: failed` in its output metadata, and an asset check on
`warehouse_audit/probe_partner_feed` turns that into a failed check that Dagster shows on the asset
and that you can alert on. [`tests/test_failure_signal.py`](tests/test_failure_signal.py) covers both
the missing feed and a delivered one.

## Run the full comparison

[`eval/run_eval.sh`](eval/run_eval.sh) builds the estate's Airflow 2.11.0 image, runs the skill's
inventory, extraction and converter into a new Dagster project, runs the skill's gates and generated
tests, then runs every DAG on both sides for the 2026-12-01 logical date and diffs the outputs. It
took 68 seconds on a laptop once the Docker image and packages were cached. The Airflow container
runs as your user (`--user $(id -u):0`, as Airflow's docs recommend), so on Linux it can write its
output to the work folder. Set `AIRFLOW_UID` to override.

```sh
git clone --depth 1 -b release-stable https://github.com/dagster-io/skills.git /tmp/skills
SKILL_DIR=/tmp/skills/plugins/dagster/skills/migrating-airflow-to-dagster ./eval/run_eval.sh
```

[`compare_outputs.py`](eval/compare_outputs.py) compares CSV and JSON files by content, DuckDB tables
row by row and SQLite tables as multisets of rows. It ignores the `run_id` in each alert line and the
warehouse path in the audit report, because each side has its own. Our results from 2026-12-30 are in
[`eval/results/`](eval/results/).

| Check | Result |
| --- | --- |
| Converter | 9 of 9 DAGs converted, 0 deferred, 0 caveats |
| `validate_defs.py` | Definitions load; 41 of 41 units match the plan |
| Generated tests | 38 passed, 8 skipped |
| Files | 6 of 6 identical, including `alerts.jsonl` |
| DuckDB tables | 4 of 4 identical (250, 222, 98 and 1 rows) |
| SQLite tables | 2 identical, 1 known difference |

The known difference is `next_ds` in `run_windows`. A manual `airflow dags test` run writes it as
2026-12-01, the same as `ds`. A scheduled Airflow run writes 2026-12-02, the same as Dagster
([`airflow-scheduled-run.txt`](eval/results/airflow-scheduled-run.txt)). `compare_outputs.py` rewrites
only that value in that column of Airflow's rows, then compares the table exactly, so a missing table,
a missing row or any other changed value still counts as a difference.

The Airflow side always uses its own SQLite metadata database under `eval/work/out_airflow/home`.
`run_airflow_side.sh` sets the database URL itself, clears any database settings inherited from your
shell and stops if Airflow would use anything else.

## What we had to do by hand

- Create the Dagster project on Python 3.12. `create-dagster` picked Python 3.14, and the converter
  pins pandas 2.1.4 from the Airflow environment, which doesn't build there.
- Install `converted_requirements.txt` and copy the estate's `include/` package. The converter prints
  both steps when it finishes.
- Add the asset check above. The converter carried over the alert we had; the check adds the one
  Dagster can see.

## What this doesn't cover

One logical date. No Dagster daemon, so schedules and the automation conditions that replace Airflow
Dataset triggers weren't run continuously. No catchup or backfill. Airflow 2.11 only. The skill's own
parity harness (`eval/results/parity.txt`) compares returned values, not files, tables or callbacks,
which is why this eval diffs the outputs.

The converted code in `src/` is the skill's output (MIT, Copyright 2026 Eric Thomas). It is excluded
from formatting so you can diff it against your own run.
