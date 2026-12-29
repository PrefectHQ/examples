# What survives an Airflow 3 upgrade autofix?

Ruff changed the way a workflow created an asset. Python still tried to import the old class at the top of the file. That one line can stop the workflow from loading.

We compared two versions of the [readiness checker](../README.md) on 30 public projects. On the 20 projects used to develop the checks, the updated version flagged 52 more blocker locations after Ruff. **On ten new projects the two versions produced identical reports.** Both spotted five stale dataset imports and two obsolete schedule arguments there. Neither caught a reporting-day problem that crossed files.

[Project results](results.csv) · [Pinned sources](projects.json) · [Ten independent checks](controls.md) · [Repeat the comparison](#repeat-the-comparison)

![Blocker locations after Ruff. Original ten projects 24 to 72. Ten documented migrations 1 to 5. Ten new projects 7 to 7.](blockers.svg)

## What to check on your next upgrade

1. **Look at the argument as well as the import.** In [Mozilla's workflow](https://github.com/mozilla/telemetry-airflow/blob/89927cc4c3ee11c9db5ba3896a3c66001efe3a68/dags/glam_fog.py#L80-L85), `ExternalTaskMarker` still received `execution_date=` after the import moved. With Airflow 3.4.0 and standard provider 1.21.0, an isolated constructor test rejected that argument and accepted `logical_date=`. The template already used `logical_date`. Render it for the same scheduled run to check the downstream date.
2. **Test the task after loading the file.** [HTTP Archive](https://github.com/HTTPArchive/dataform/pull/384) changed how a sensor reads another task's output. Ruff and the original checker both had zero findings on the edited copy. The updated checker asks for review at `airflow/dags/common/cdn_cache.py:115` because the SDK run object lacks `get_task_instance`.
3. **Read the findings outside the score.** Of 77 post-edit blocker locations in the development projects, 67 had no DAG ID. Helpers and plugins can affect several workflows. The CLI now shows those findings first and flags Gusty-generated workflows for inventory review.
4. **Check the date you actually mean.** In [OpenCVE](https://github.com/opencve/opencve/pull/850), a 2 a.m. workflow needed the previous day's report. The schedule and date calculation lived in different files. After Ruff all three scans were silent. Test the report date with the timetable you deploy.

![Additional locations in the development sample. 46 marker arguments, five obsolete imports and one schedule key.](breakdown.svg)

## Read the numbers

A blocker is a source location with an incompatible pattern if that line runs. A review needs runtime or configuration evidence. Several files may share one cause. Counts exclude actual task runs, time saved and outage estimates.

| Ten projects per group | Blockers on original files | Blockers after Ruff | Reviews after Ruff | Partial inventories after Ruff |
| --- | ---: | ---: | ---: | ---: |
| Original sample | 203 → 251 | 24 → 72 | 192 → 207 | 9 → 10 |
| Documented migrations | 9 → 13 | 1 → 5 | 81 → 113 | 6 → 6 |
| Independent sample | 166 → 166 | 7 → 7 | 39 → 39 | 4 → 4 |

Each arrow compares the original checker with the update on **identical input files**. Reading across the columns shows how automated edits changed the input. The original sample and documented migrations informed the rules. The new projects were selected separately from merged migration PRs, with distinct owners and pinned Airflow 2 source. The rules and project selection were frozen before scanning the new sample.

- **Original projects.** The 48 additional blocker locations came from 46 legacy marker arguments and two obsolete imports. Wikimedia alone accounts for 37 marker calls in conditional code. Check whether those branches run. Cal-ITP's Gusty factory explains the additional partial inventory.
- **Documented migrations.** We reviewed [35 selected decisions](migration-cases.csv) against upgrade PRs and follow-ups. Ten cases had no matching signal from either tool after Ruff. The update flagged seven of those ten. It also cleared six false schedule warnings across Openverse and VEDA. A seventh warning became a precise blocker. The remaining misses include a schedule attribute, a legacy trigger import and a templated path. The sample includes unknowns, manual tests, refactors and resolved cases. It cannot establish an overall accuracy rate.
- **New projects.** On original files, both versions flagged the same [eight of ten selected changes](controls.md). After Ruff we verified five lingering imports in [London transport](https://github.com/mahufa/london-transport-pipeline/pull/4) and the [French business directory](https://github.com/annuaire-entreprises-data-gouv-fr/search-infra/pull/654). [PyCon Taiwan](https://github.com/pycontw/pycon-etl/pull/159) had two cleanup files with file-wide lint suppressions. A separate Ruff run with `--ignore-noqa` flagged both. The default comparison respects those suppressions.

The cases CSV records source locations and PR links. On the edited copies, `checker` and `ruff` denote a direct signal for the issue, `neither` a miss and `resolved` a removed issue. The remaining rows distinguish manual, unresolved, unparsable and false-warning cases. The CSV records original source anchors even when an edit moved a line.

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

To run all 30 projects, omit `--only` and use a new output directory. This downloads pinned repository snapshots and can take several minutes. Use `--group original`, `--group migration` or `--group holdout` to run one group. For offline runs, supply clean pinned checkouts, a skills repository containing the specified commit and a local Ruff 0.17.6 executable. Omit `--fetch`. The scanner loads the pinned analysis scripts and parses project source without importing or running project workflows.

[The runner](reproduce.py) executes Ruff with `--isolated --preview --select AIR3 --no-cache` and runs both checkers on the same directories. Only a temporary copy receives `--fix --unsafe-fixes`. The runner then scans that copy again. Five of 30 projects reached Ruff's iteration limit in at least one file. The results describe the resulting copies, including any unfinished edits. Review unsafe changes manually.

Each run writes a CSV, per-file hashes, command metadata, raw JSON and stderr. Keep those logs local because they contain paths and source excerpts. Compare `results.csv` with the [reference results](results.csv). The runner records both phases. `base` denotes the merged checker and `new` the update. Checker exit 2 with valid JSON means partial coverage, which takes precedence over blockers. Malformed output is an error.

A clean scan means none of the implemented rules matched the inspected files. Load your DAGs in the target environment, exercise representative tasks and callbacks, and compare dates and outputs before switching.
