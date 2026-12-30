# What can still break after an Airflow 3 upgrade?

**Latest results** · [100 public projects](pilot-100/README.md) · [20 controlled migration scenarios](agent-study/README.md)

The 100-project study includes the 40 below. The controlled scenarios are separate and use synthetic data.

## Original 40-project study

A report runs every morning at 2 a.m. and summarizes yesterday’s data. After an upgrade it can run on time, finish successfully and summarize **today** instead. An import test will never tell you which day the report used.

The [readiness checker](../README.md) scans local Airflow source before an upgrade. It flags code that can stop a workflow from loading and points to calculations worth testing. Teams comparing an upgrade with a move to Dagster can use that list alongside the migration estimate to decide which workflow to test first.

[Project results](results.csv) · [Pinned sources](projects.json) · [Ten fresh projects](independent.md) · [Repeat the comparison](#repeat-the-comparison)

## A report can run for the wrong day

[OpenCVE](https://github.com/opencve/opencve/pull/850) puts the schedule in one file and calculates the report day in another. The original checker missed the connection. The new one follows the imported task to [the date lookup](https://github.com/opencve/opencve/blob/e0b7a0855550d9bf62371c92d12f35cd359e0ab9/scheduler/dags/includes/tasks/reports.py#L229) and asks you to verify the result.

We tested the same January 2 run with two Airflow 3.4.0 timetables in isolation. We also scanned the two relevant files before and after the project's fix. Only the earlier version raised the date warning.

![For a January 2 run at 02:00 UTC, the old calculation selected January 1 or January 2 depending on the timetable. The corrected calculation selected January 1 in both cases.](breakdown.svg)

Airflow 3 [changed the default for bare cron schedules](https://airflow.apache.org/docs/apache-airflow/stable/installation/upgrading_to_airflow3.html#breaking-changes). The interval can start at the trigger time. OpenCVE wanted the previous calendar day and used the interval end minus one day. Your task may need a different window. **Compare the actual rows or filename for the same scheduled run** before changing the calculation.

## What the checker caught

We compared the [merged checker](https://github.com/PrefectHQ/examples/pull/89) and this update on identical source files before and after Ruff applied automatic Airflow migration edits. A blocker marks a source location to inspect. Multiple locations may reflect one problem, and some branches may never run.

![Blocker locations after Ruff, before and after the checker update. Original projects 24 to 102, documented migrations 1 to 5, first test group 7 to 36, fresh projects 0 to 3.](blockers.svg)

**On ten fresh projects**, only [Ro-dou](https://github.com/gestaogovbr/Ro-dou/pull/290) produced different results. Three obsolete `Dataset` imports survived Ruff’s edits. The merged checker missed all three. The first draft and the latest version found all three. The project changed each import during migration. The latest operator and reporting-day rules added no findings in this sample. [Review the individual changes and limits](independent.md).

**On the 30 projects we used while improving the rules**, blockers after Ruff rose from 32 to 143. Two arguments explain 103 of the 111 extra locations. We saw `provide_context` 57 times and `execution_date` on `ExternalTaskMarker` 46 times. Wikimedia alone had 37 conditional marker calls. These counts measure how often patterns occur. They cannot tell us how many runs would fail.

| Group of ten | Blockers on original files | Blockers after Ruff | Reviews after Ruff | Partial inventories after Ruff |
| --- | ---: | ---: | ---: | ---: |
| Original projects | 203 → 281 | 24 → 102 | 192 → 207 | 10 |
| Documented migrations | 9 → 13 | 1 → 5 | 81 → 113 | 6 |
| First test group, later used for fixes | 166 → 195 | 7 → 36 | 39 → 41 | 4 |
| Fresh projects, rules frozen | 4 → 7 | 0 → 3 | 6 → 6 | 2 |

Read each arrow as merged checker → updated checker. A partial inventory means the tool could not confidently list all workflows. Review file findings first, especially in shared helpers that have no workflow score.

## Five causes behind twelve files that failed to load

Of the original ten projects, six had usable Airflow 2 load results. Twelve files in four of those projects developed new import failures after the upgrade and automated edits. We traced each failure to its cause, including shared code, and checked for a matching warning on the relevant line. [See the file-by-file matches](known-cases.csv).

| Cause | Failed files | Merged checker | First draft | Current draft | Ruff after edits |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ferlab’s obsolete dataset import | 3 | 3 | 3 | 3 | 0 |
| Mozilla’s marker argument | 3 | 0 | 3 | 3 | 0 |
| Google Cloud’s mapped operator import | 1 | 0 | 1 | 1 | 0 |
| OpenSourcePolitics’ shared operator argument | 4 | 0 | 0 | 4 | 4 |
| Mozilla’s SubDAG import | 1 | 0 | 0 | 1 | 1 |
| **Total** | **12** | **3** | **7** | **12** | **5** |

One [shared operator call](https://github.com/OpenSourcePolitics/airflow-orchestration/blob/704a3579e8b8e016fda9c2bf8611246fe4aa9b5f/dags/data_utils/dags_utils/orchestration_utils.py#L59-L65) explains four files. The checker reports the offending line. We traced the four callers manually. Ruff already identified this argument and the [removed SubDAG operator](https://github.com/mozilla/telemetry-airflow/blob/89927cc4c3ee11c9db5ba3896a3c66001efe3a68/dags/bhr_collection.py#L21). The standalone checker now gives those explanations too.

These historical failures informed the rules. **12 of 12 measures known cases only.** We did not load or execute the 40 projects’ workflows. The commands below reproduce the source scans. The counts of failed files come from earlier load tests.

## Other checks and remaining gaps

- In [35 migration decisions](migration-cases.csv), the update flagged seven of ten cases that both tools originally missed after Ruff. Three stayed undetected, including a template path. Six incorrect schedule warnings disappeared. A seventh became a specific blocker.
- The [first ten test projects](controls.md) exposed the imported reporting task and a removed operator argument. We then used those cases to improve the checker. Only the final ten projects remained independent.
- A shared task helper can still hide a dependency. Dynamic workflow generation, custom wrappers and configuration changes need a representative run. [HTTP Archive](https://github.com/HTTPArchive/dataform/pull/384) illustrates why a task can fail even after a workflow loads.

## Repeat the comparison

Use a Git checkout of this branch containing [the original checker](https://github.com/PrefectHQ/examples/commit/2656c9c82f5fc677448e750ed963ff2716d46134), Python 3.12, Git and uv. Start in `dagster/integrations/airflow-readiness`. This example fetches just Mozilla and the pinned analysis scripts.

```sh
work=$(mktemp -d)
git init -q "$work/skills"
git -C "$work/skills" fetch -q --depth=1 https://github.com/dagster-io/skills.git d42e0aedd1e6fea0b008436a2cbcf097296e52db
uv run --python 3.12 --locked --with ruff==0.17.6 python -I benchmark/reproduce.py \
  --fetch --sources "$work/projects" --skills "$work/skills" \
  --only mozilla/telemetry-airflow --output "$work/mozilla"
cat "$work/mozilla/results.csv"
```

To run all 40 projects, omit `--only` and use a new output directory. This downloads pinned repository snapshots and can take several minutes. Use `--group original`, `--group migration`, `--group holdout` or `--group independent` to run one group. The last group contains the ten fresh projects. The earlier `holdout` group became development data in round two. For offline runs, supply clean pinned checkouts, a skills repository containing the specified commit and a local Ruff 0.17.6 executable. Omit `--fetch`. The scanner loads the pinned analysis scripts and parses project source without importing or running project workflows.

[The runner](reproduce.py) executes Ruff with `--isolated --preview --select AIR3 --no-cache` and runs both checkers on the same directories. Only a temporary copy receives `--fix --unsafe-fixes`. The runner then scans that copy again. Five of 40 projects reached Ruff's iteration limit in at least one file. The results describe the resulting copies, including any unfinished edits. Review unsafe changes manually.

Each run writes a CSV, per-file hashes, command metadata, raw JSON and stderr. Keep those logs local because they contain paths and source excerpts. Compare `results.csv` with the [reference results](results.csv). The runner records both phases. Use [the original study revision](https://github.com/PrefectHQ/examples/tree/32e7af3e8aa35bc6c30588ba6061e035d6c0d6ca/dagster/integrations/airflow-readiness/benchmark) to reproduce the historical CSV exactly. `base` denotes the merged checker and `new` the update. Checker exit 2 with valid JSON means partial coverage, which takes precedence over blockers. Malformed output is an error.

A clean scan means none of the implemented rules matched the inspected files. Load your DAGs in the target environment, exercise representative tasks and callbacks, and compare dates and outputs before switching.
