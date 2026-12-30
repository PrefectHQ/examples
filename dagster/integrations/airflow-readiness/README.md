# Dagster migration and Airflow 3 readiness checker

Should you move a workflow to Dagster or upgrade it to Airflow 3? Scan your
Airflow 2 project to see how you could migrate each DAG to Dagster 1.13+,
roughly how many days it might take and which Airflow 3.4 upgrade risks
deserve a closer look.

Use the report to choose a small Dagster pilot. It estimates the work and
suggests what to test. The [Airflow-to-Dagster migration skill](https://github.com/dagster-io/skills/tree/master/plugins/dagster/skills/migrating-airflow-to-dagster)
handles conversion separately. The checker's optional `--fix` flag only
applies Ruff fixes for Airflow.

[Compare 100 public projects](benchmark/pilot-100/README.md) or
[see which agent edits passed the migration tests](benchmark/agent-study/README.md).
The first study checks source files. The second runs controlled examples
against Airflow 2.11 and 3.4.

## Try it

From this folder, with [uv](https://docs.astral.sh/uv/) and Git installed, run

```sh
uv run --locked python main.py sample
```

The [orders DAG](sample/dags/orders.py) exports a daily file. Its old import
can break on Airflow 3, and a schedule change could put the wrong date in
the filename. The [notification DAG](sample/dags/notify.py) has no findings
under these rules. Here is an excerpt from the report.

```text
Dagster migration and Airflow 3 readiness checker
Airflow 3.4 static scan | No inventory warnings | 2 DAG rows
Suggested Dagster routes | 2 native | 0 observe or bridge | 0 deferred
All findings: 1 blocker, 1 review
Outside DAG scores: 0 blockers, 0 reviews
...
DAG | Airflow 3 risk points | Dagster migration estimate and route
  orders | 3 pts | XS ~0.5 days, native rewrite
  notify | 0 pts | XS ~0.5 days, native rewrite
```

Both DAGs have the same half-day Dagster estimate. The three points for
`orders` prioritize Airflow upgrade risks. They do not mean three days of work.

### What would a Dagster pilot look like?

For `orders`, model the daily export as a Dagster asset with one partition per
day. Choose a known Airflow run and record the file it wrote. Materialize the
corresponding Dagster partition in isolation and compare the date in
`orders/{ds}.csv`, the interval bounds and the file contents. A successful
run alone cannot tell you whether you exported the right day.

For the Airflow upgrade, remove the unused `airflow.datasets` import from a
copy and scan again. The score for `orders` drops from 3 to 1. Check the
[cron timetable setting](https://airflow.apache.org/docs/apache-airflow/3.4.1/configurations-ref.html#create-cron-data-intervals)
and compare the filename for that same run.

For your project, confirm the workflow IDs and task counts against Airflow
before choosing a pilot. Resolve incomplete inventories and findings without
a DAG ID first. Then use the suggested route for each workflow.

- **Native conversion or rewrite.** Try the migration skill on a trusted
  workflow in isolation. Review the generated code and compare its results
  with Airflow. For a flagged SQL window, replay a known nonempty batch and
  add a blocking asset check for the expected row count before downstream
  assets use that batch.
- **Observe or bridge.** If a DAG needs more design work, check whether
  [Dagster Airlift](https://github.com/dagster-io/skills/blob/d42e0aedd1e6fea0b008436a2cbcf097296e52db/plugins/dagster/skills/migrating-airflow-to-dagster/reference/airlift.md)
  can show its runs in Dagster while it continues running on Airflow 2.
- **Defer.** Keep the DAG on Airflow while you resolve the design questions.

Before switching schedules, [check the cutover](../airflow-cutover/) for
gaps or overlaps between the last Airflow run and the first Dagster partition.

## Check your project

```sh
uv run --locked python main.py /path/to/airflow
uv run --locked python main.py /path/to/airflow/dags --json --fail-on-blocker
```

Use the project root to include SQL templates and API clients outside `dags/`.
Keep generated Dagster code outside that root. The pinned migration skill
can count a Dagster asset as an Airflow workflow if the file mentions
`airflow`, even in a comment. For a mixed repository, scan a clean copy
of the Airflow sources and their helpers.

The scanner reads local files without importing DAGs or sending them to a service.
It requires no Airflow installation, scheduler, Dagster deployment or AI credentials.
By default, Git downloads a [pinned version of the Dagster migration skill](https://github.com/dagster-io/skills/tree/d42e0aedd1e6fea0b008436a2cbcf097296e52db/plugins/dagster/skills/migrating-airflow-to-dagster)
into a temporary directory on each invocation. The scanner verifies both scripts
against SHA-256 hashes before loading either one.

For offline use, install the locked dependencies first and provide a local
`dagster-io/skills` clone containing the pinned commit.

```sh
uv run --offline --locked python main.py /path/to/airflow --skills-repo /path/to/skills
```

## Run Ruff with the readiness checker

Add `--ruff` for a **read-only** scan that includes [Ruff](https://docs.astral.sh/ruff/).
The locked environment supplies Ruff. The regular command still runs the
standalone checker, as in the [original benchmark](benchmark/README.md).

```sh
uv run --locked python main.py /path/to/airflow --ruff
uv run --locked python main.py /path/to/airflow --ruff --json --fail-on-blocker
```

Ruff checks the same Python files using its preview Airflow 3 rules (`AIR3`)
and [unused imports](https://docs.astral.sh/ruff/rules/unused-import/) (`F401`).
The report limits F401 to known obsolete imports of `DummyOperator`, `days_ago`,
`Dataset` and `SubDagOperator`. We ignore project Ruff settings for a consistent
scan. Ruff still respects inline `noqa` comments.

Try both tools on a temporary file. The old import can prevent Python from
loading the workflow. The obsolete schedule setting is hidden in a dictionary.

```sh
demo=$(mktemp -d)
cat > "$demo/orders.py" <<'PY'
from airflow.sdk import DAG
from airflow.utils.dates import days_ago

options = {"schedule_interval": "@daily"}
with DAG("orders", **options):
    pass
PY
uv run --locked python main.py "$demo" --ruff
uv run --locked python main.py "$demo" --fix
```

**`--fix` edits files in place** and includes `--ruff`. Ruff removes the unused
`days_ago` import. The checker still flags `schedule_interval` in the updated
file. Change the key to `schedule` and verify the intended reporting day.

Use a clean working tree or a copy. The command requests only fixes Ruff
classifies as safe, then rebuilds the inventory and reports remaining findings.
It skips F401 cleanup in `__init__.py` and keeps guarded imports. If the
cleanup would change any other code, the file keeps its unused imports for
manual review. Inspect the diff before running the upgraded workflows.

The report credits Ruff by rule code. A shared finding such as
`schedule-interval + Ruff AIR301` counts once. In JSON, `source` is
`checker`, `ruff` or `both`. Each finding lists matching Ruff codes in `ruff`.
The top-level `ruff` object records the version, file count and changed paths.

## Read the report

- **Coverage** comes first. Check for unparsed files and generated DAGs,
  including Gusty factories. The inventory can miss dynamic definitions even
  when it has no warnings. Review findings without a DAG ID before using the
  scores. A shared helper can break several workflows and receive no points.
- **Upgrade points** count each rule once per Python DAG. A blocker adds two
  points. A review adds one. Points help prioritize investigation. Zero means
  the scanner found no matching rule.
- **Dagster days** come directly from the skill's [planner](https://github.com/dagster-io/skills/blob/d42e0aedd1e6fea0b008436a2cbcf097296e52db/plugins/dagster/skills/migrating-airflow-to-dagster/scripts/plan.py)
  using its static inventory and task classifications. Treat these as rough
  planning estimates for an AI-assisted migration. The tool performs no
  conversion and assumes no AI speedup. Validate the estimate on one DAG
  before budgeting a migration. Days and upgrade points use different units.
- **Findings** include a relative path, line and next step. JSON also includes
  the affected DAG IDs, task counts, migration routes and the skill revision.
  A shared import affects every DAG in the file. Unattributed findings appear
  separately and contribute no points.

### Which workflows did the checker find?

The checker reads source code without importing your project. It can recover
IDs from simple string constants, unambiguous imports, f-strings and short
loops such as `for region in ("east", "west")` with `DAG(dag_id=f"sales_{region}")`.
It also recognizes some IDs from read-only string dictionaries, named lists,
filename expressions and simple configuration classes that assign a literal or
formatted string to `self.dag_id`. The checker never instantiates the class.

A project can contain a mix of recognized and unrecognized declarations.
For example, if one file uses `DAG` and another imports it as `Workflow`, the
planner can miss the second declaration. When the checker can trace the
import, it reports the missing declaration with its file and line, leaves
it unscored and returns exit code 2. Compare the IDs and task counts with
the workflows Airflow actually loads. A scan with no warnings can still
miss workflows built at runtime. A function name from a loop over external
configuration is not enough to identify the registered workflow.

Some projects call a shared Python function to build workflows at runtime.
The terminal shows a sample of these calls. The `factory_calls` list in
`--json` includes the call site, builder location and candidate ID when known.
One call can create zero or several workflows, so these calls receive no
score. Check runtime configuration and the Airflow registry before estimating
the work for a partial inventory.

### Can a successful query return the wrong numbers?

Consider a billing workflow scheduled at 02:00 UTC. Its query counts orders
between two consecutive runs.

```sql
SELECT COUNT(*) FROM orders
WHERE created_at >= '{{ data_interval_start }}'
  AND created_at < '{{ data_interval_end }}'
```

For a January 2 run, an interval from January 1 at 02:00 to January 2 at
02:00 might contain three orders. If both bounds become January 2 at 02:00,
the same query succeeds and counts zero. Check the deployment's
[timetable and data interval](https://airflow.apache.org/docs/apache-airflow/3.4.0/authoring-and-scheduling/timetable.html#data-interval-shape).
Compare row counts, totals and output partition names at the same trigger
time before and after upgrading.

- `empty-window` flags this pattern on a single column in a literal query or
  a relative SQL file used by a recognized SQL operator. The warning names
  linked workflows with a bare duration or cron schedule, including some
  cron strings imported from local files. Both bounds can use the same
  simple formatting, such as `.isoformat()` or `.strftime("%Y-%m-%d")`.
  For simple Python tasks it can also follow both interval arguments to
  a SQL f-string passed to a database client. Parameter maps, conversions
  in other helpers, ambiguous imports and custom operators can be missed.
  A separate `delta-schedule` review concerns when the workflow runs.
  Verify both the trigger time and the rows returned by the query.
- `request-window` flags paired start and end parameters in literal cron
  configurations for API requests. Inspect how the API treats equal bounds.
  The checker leaves the finding unscored because the caller can build
  workflows dynamically.

Both warnings require review. Neither rule changes your schedule or data.
The checker excludes dates used only in recognized Slack message literals
from the cron business-date review. Manual runs can still fail if those
messages refer to a missing date key.

### Can the right cadence still produce the wrong date?

Yes. In a test migration, the inventory job still ran at 07:30 UTC on
March 1, but its snapshot label changed from February 29 to March 1.
Another workflow kept its 45-minute cadence and started at midnight
instead of 00:45.

The `delta-schedule` review points to a duration passed directly as
`schedule`, including simple constants and unpacked dictionaries. With
Airflow 3.4's default [duration schedule setting](https://airflow.apache.org/docs/apache-airflow/3.4.0/configurations-ref.html#create-delta-data-intervals),
the trigger time can become the start of the data interval. Compare the
first scheduled run on both versions. Then pick a common trigger time and
compare `data_interval_start` and the actual partition or filename.

If the job needs the preceding interval, test an explicit timetable in
Airflow 3.4. For example, replace `schedule=timedelta(minutes=45)` with
`schedule=DeltaDataIntervalTimetable(timedelta(minutes=45))` after importing
`DeltaDataIntervalTimetable` from `airflow.timetables.interval`.

If the job should act at the trigger time, the plain duration may be
correct. The checker cannot infer that intent or read scheduler settings.
It leaves the choice to you, even with `--fix`. A schedule can appear
outside the scores when the workflow ID is determined at runtime.

### Will the first batch after downtime cover the right interval?

A historical replay can pass even if the first live batch shifts. In a
controlled migration with a 115-minute schedule and catchup disabled,
Airflow 2.11 selected 06:25 to 08:20 UTC at 10:00. Counting back from 10:00
selected 08:05 to 10:00 instead. Only 15 minutes overlapped.

The `restart-window` review looks for a loop that builds a literal options
dictionary immediately before `with DAG(..., **options)`. It checks duration
schedules under `schedule` or `schedule_interval` when `catchup` is false
or comes from the loop. For a mixed set, check the workflows with
`catchup=False`. Simulate a restart between scheduled runs and compare
both interval bounds with the original workflow. Unresolved workflow IDs
stay outside the scores. The checker leaves the scheduling policy unchanged.

### Other upgrade signals

| Signal | What to check |
| --- | --- |
| Generated imports | An edit can introduce a path like `from airflow.dag import DAG`. Check the exact imports against Airflow 3.4. For DAGs and task decorators, use `from airflow.sdk import DAG, task`. The checker covers seven specific invalid imports and treats conditional or deferred imports as review items. |
| Old dataset imports | Remove stale `from airflow import Dataset` and `airflow.datasets` imports even when autofix already added `airflow.sdk.Asset`. |
| Mapped operators | Airflow 3.4 cannot load `airflow.models.mappedoperator`. Check `MappedOperator` and `OperatorPartial` in `airflow.sdk.definitions.mappedoperator` against your pinned version. The shorter `from airflow.models import MappedOperator` still works in 3.4.0. |
| `DagBag` | The [old module](https://github.com/apache/airflow/blob/3.4.0/airflow-core/src/airflow/models/dagbag.py) still forwards the import. The [new constructor](https://github.com/apache/airflow/blob/3.4.0/airflow-core/src/airflow/dag_processing/dagbag.py) rejects `include_examples`. |
| Schedule and task context | Check `schedule_interval`, omitted schedules, bare cron dates, [manual runs without a logical date](https://github.com/apache/airflow/blob/3.4.0/task-sdk/src/airflow/sdk/execution_time/task_runner.py) and removed template keys. |
| `ExternalTaskMarker` | An import update can leave `execution_date=` behind. Use `logical_date=` and verify the rendered date points to the intended downstream run. The checker looks for explicit keywords on directly imported or aliased Airflow markers. It checks template keys separately. |
| Legacy operators | Remove `provide_context` from Python, branching and short-circuit operators. Check the callable accepts the context keys it uses. Replace removed SubDAG imports and review dependencies before regrouping tasks. |
| Imported task dates | A cron workflow can call a task defined elsewhere. Verify the expected report day when that task reads `data_interval_start` with `.date()` or `.strftime()`. [See the 2 a.m. example](benchmark/README.md#a-report-can-run-for-the-wrong-day). |
| Task runtime | Check `dag_run.dag.dag_id`, task instance lookups on the run and `ti.dag_run`. The SDK objects available to a worker differ from the database models. Test a representative task with real inputs. |
| Metadata database | Check session creation and ORM queries. A rewritten import can leave a SQLAlchemy query targeting `airflow.sdk.Connection`. The SDK class is not an ORM model. For a task that reads a connection, check `Connection.get()`. |
| Clients and alerts | Test Airflow REST v1 DAG endpoints and verify that legacy SLA alerts have a replacement. |

The checker flags direct module-level imports of `Dataset` from `airflow`
and the removed `mappedoperator` module as blockers. It asks for review
when these imports occur inside a function, conditional or fallback.

The checker follows simple dictionaries unpacked into `DAG` or `@dag`. For
example, `options = {"schedule": None}` sets a manual schedule when passed
as `**options`. A legacy `schedule_interval` key is flagged where the
dictionary defines it, with the affected DAG IDs in the JSON report.
For imported, modified or computed mappings, `unknown-schedule` asks you
to check the arguments before assuming the schedule was omitted.

These operator checks follow direct imports and aliases. Explicit `provide_context`
keywords count even when set to `False`. Calls in conditional or fallback branches
get a review. The reporting-day check follows a direct call to an imported
`@task` in a uniquely resolved Python file under the scan root, the calling
file's directory or its `dags` directory. It cannot establish the runtime
import path, follow arbitrary wrappers or decide which day a report should use.

Exit status is `0` for a completed scan, `1` for blockers with
`--fail-on-blocker`, and `2` for errors or incomplete scans. Incomplete
takes precedence. Check for unparsed files, duplicate IDs, generated DAGs
or an empty inventory.

The skill inventories supported YAML DAGs for migration estimates only.
The Python rules cover common syntax. They can miss custom wrappers, dynamic
DAGs and cross-file references. Scan a regular checkout without symlinks.
Use this report alongside the [Airflow upgrade guide](https://airflow.apache.org/docs/apache-airflow/3.4.1/installation/upgrading_to_airflow3.html)
and test actual task outputs before cutover.

## Run the tests

```sh
uv run --locked python test_readiness.py
```

Set `SKILLS_REPO=/path/to/skills` to run the tests with a local clone.
