# Airflow 3.4 readiness on 100 pinned projects

The updated checker listed **136 previously unlisted workflows** across 11 projects, corrected 30 workflow names and withdrew five guesses. That puts the net gain at **131 rows**. It also surfaced two omitted schedules and one API date range to test. Neither scan executed a workflow.

A developer searching Airflow for `dag` may find nothing useful. [Amsterdam](https://github.com/Amsterdam/dataservices-airflow/blob/54606a638626a26bec24e5fafb4242488638e4d9/src/dags/aardgasvrijezones_az.py#L24) reused that Python variable across many files. Reading the actual ID argument revealed 70 additional rows in that project alone. [Toronto](https://github.com/CityofToronto/bdit_data-sources/blob/4c1f92158d2371d621dc6896b4b667c20fb7a6bf/dags/ecocounter_check.py#L45) used a different name for its Python function and its Airflow workflow. The update reports the Airflow name.

## What changed in the checker

Both revisions use the same pinned migration skill and Ruff version. We compared the same 8,237 files from 100 public project snapshots, including 5,641 Python files. The numbers below come from the same copies after Ruff's AIR3 migration pass.

| Measure | Previous `b9fc252` | Updated `d2d545b` |
|---|---:|---:|
| Named workflow rows | 1,943 | 2,074 |
| Projects with zero named rows | 9 | 9 |
| Projects with inventory warnings | 44 | 46 |
| Inventory warnings | 278 | 234 |
| Standalone blockers | 336 | 336 |
| Standalone review findings | 681 | 684 |
| Blockers with `--ruff` | 764 | 764 |
| Review findings with `--ruff` | 860 | 863 |

The [agent trials](../agent-study/README.md) used the earlier revision `cc48991`. After adding checks for invalid imports, we repeated this 100-project comparison with `d2d545b`. All 100 rows of aggregate metrics matched.

The raw change was 166 new ID and file pairs and 35 removed pairs across 17 projects. Checking the original source showed 30 replacements of a Python alias on the same workflow declaration. Each replacement counts as one addition and one removal. The remaining five removals came from explicit IDs the checker could not determine. The checker also identified 299 calls to workflow builders across 16 projects, including 219 in Taipei. Those calls stay outside the named workflow count because one call can produce several workflows or none.

All changes from the earlier 44-project review reproduced. The checker resolved one previously empty inventory in [news-analysis-pipeline](https://github.com/CarlosDiazData/news-analysis-pipeline/blob/687f2e71115610dc6490dcba8ef678f806db1320/dags/news_etl_dag.py#L32). It now flags three formerly clear inventories for review. [Bluecore](https://github.com/blue-core-lod/bluecore-workflows/blob/291e04b5d7dfc690261bedeac866d76fab80fbb3/ils_middleware/dags/alma.py#L48) loops over a named list. [Pixbyt](https://github.com/ryanho87/pixbyt/blob/7fa22cddd7b47c3271c7d212ce5504b225aefbfa/plugins/airflow/dags/pixbyt.py#L63) derives names from configuration and now has zero named rows. [BC Gov](https://github.com/bcgov/cas-airflow/blob/bf5d35dc325a47aa9f41b43598131f11d0335cd1/dags/automated_email_test_dag.py#L26) derives two names from a filename. The fifth withdrawal was [an imported name in search-infra](https://github.com/annuaire-entreprises-data-gouv-fr/search-infra/blob/3a9afc3ea31b74a6e14c9acd53cea23d17d80ae4/workflows/data_pipelines/etl/dag.py#L126), already in the partial group.

## Three new locations to review

- [London transport](https://github.com/mahufa/london-transport-pipeline/blob/ab819fee28030291cb1f3b8f6755f04393f20d3e/dags/extract_factory.py#L65) passes both data interval bounds into a daily road disruption request. Compare the rendered dates for the same scheduled run before and after upgrading. Equal bounds could produce an empty result without a failed task.
- [Google Cloud](https://github.com/GoogleCloudPlatform/ml-auto-solutions/blob/5307e70a31470f346285916194386138b9c1ebb1/dags/map_reproducibility/a3mega/llama_3_1_70b_nemo_gcsfuse.py#L47) and [Amsterdam](https://github.com/Amsterdam/dataservices-airflow/blob/54606a638626a26bec24e5fafb4242488638e4d9/src/dags/bbga.py#L40) omit a schedule. Check whether each workflow should run automatically.

The three locations surfaced on both the originals and the migrated copies. No new SQL window match appeared in this sample. Review findings identify checks to perform. They cannot establish production failures.

## What Ruff added and what fixes left behind

| Updated checker | Blockers | Reviews | Projects with blockers |
|---|---:|---:|---:|
| Original files, standalone | 1,497 | 687 | 72 |
| Original files, with Ruff | 2,698 | 11,570 | 83 |
| After AIR3, standalone | 336 | 684 | 41 |
| After AIR3, with Ruff | 764 | 863 | 59 |
| After AIR3 and attempted checker fixes, with Ruff | 612 | 863 | 51 |

After AIR3 the combined report contained 1,627 findings. The checker and Ruff agreed on 270, Ruff contributed 607 more, and the checker contributed 750 more. This compares the tools' reporting scopes. Finding counts alone cannot establish accuracy.

![After the AIR3 pass, automatic fixes reduced obsolete unused imports from 155 to 2 and blocker warnings from 764 to 612.](fixes.svg)

**Targeted fixes.** We isolated 108 previously identified files from 11 projects. The updated checker flagged and removed 96 unused imports of obsolete Airflow symbols, including 86 DummyOperator, two days_ago, seven Dataset and one SubDagOperator. It left 12 schedule settings passed through dictionaries in place and kept their warnings. These are known cases selected from a previous audit.

**Full-project fixes.** The combined scan marked 155 findings with Ruff's F401 unused-import code across 22 projects. On disposable copies, `--fix` completed for 94 projects, changing 153 files in 21. All 94 reports matched a fresh scan and a second fix made no further edits. Ruff failed to converge in six projects. The checker refused those edits and the input hashes stayed identical. We kept their original findings in the final row of the table. Two F401 findings remained, both in cloud-bulldozer/airflow-kubernetes, even though both files passed in isolation.

Clearing 153 F401 findings removed 152 blockers. In [VEDA](https://github.com/team-odsi/veda-data-airflow/blob/bf4ae53b1ee09beb44d65cd5f1ebd6a6d75df4f6/dags/veda_data_pipeline/groups/processing_tasks.py#L9) the unused Dataset name shared an import line with DatasetAlias, so the obsolete module warning remained.

## Reproduce offline

Use the locked Python 3.12 environment with PyYAML 6.0.5 and Ruff 0.17.6, plus Git with `--no-lazy-fetch` support. Supply a clone of PrefectHQ/examples containing both checker commits (`b9fc252` and `d2d545b`) and a clone of dagster-io/skills containing `d42e0aedd1e6fea0b008436a2cbcf097296e52db`. Place each pinned source from [sources.csv](sources.csv) in a local directory named by replacing the slash in its project name with an underscore. Include the [Toronto submodule](https://github.com/CityofToronto/bdit_dag_utils/tree/d4c328f06c388ed0edf56636cf9c1840b202bdde) at `CityofToronto_bdit_data-sources/bdit_dag_utils`. Keep the scoped trees clean.

Run from this directory.

```sh
uv run --project ../.. --locked --python 3.12 python -B replay.py --examples /path/to/examples --skills /path/to/skills \
  --sources /path/to/sources --output /path/to/results
diff -u metrics.csv /path/to/results/metrics.csv
```

[replay.py](replay.py) verifies the SHA-256 digest of each scoped tree before and after the original `ruff check --isolated --preview --select AIR3 --no-cache --fix --unsafe-fixes` pass. That pass recreates the historical experiment on temporary copies. Six projects reached the Ruff iteration limit, so those copies reflect partial edits. The subsequent checker `--fix` test uses its default safe edits. No project dependencies or Airflow environment are needed.

[metrics.csv](metrics.csv) contains one row per project. Column names use `before` or `after` for the AIR3 pass, `previous` or `updated` for the checker, and `standalone` or `combined` for Ruff integration. A notice means an incomplete inventory. The `fixed_` fields are blank when the checker refused edits. [targets.csv](targets.csv) lists the isolated files and their lines after AIR3. The `n` column joins all three tables.

The CSV records additions and removals. To separate corrected labels from new rows, use `--details` and review the changed IDs against their original source declarations. Keep those detailed logs local.

The sample combines migration cases, examples and active projects with varied workloads. The first 40 and additional 60 informed tool development. They cannot estimate failure rates in all Airflow projects. Counts are source locations or reported workflow IDs, and several may share one root cause.
