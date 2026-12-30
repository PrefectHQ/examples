# How to audit the Airflow upgrade study

We asked whether adding feedback from the [readiness checker at the tested revision](https://github.com/PrefectHQ/examples/tree/5920776a6b48fdbe8ebf01174502231dba9d6ed6/dagster/integrations/airflow-readiness) changed the first file a model returned. We measured success against behavior observed in Airflow 2.11.0. A separate analysis asks which problems a reviewer could spot by scanning the returned file.

## Read the evidence

[The pair table](pairs.csv) has one row per workflow, model and repetition. The `first` column gives the order of the conditions. `ruff` and `plus` point to source labels within that workflow's [case file](cases/). The labels restart for each workflow.

| Case field | Meaning |
| --- | --- |
| `starter`, `requirement`, `ruff`, `checker` | Files after safe edits, task description and both sets of diagnostics. The program combines them with [the common instruction](instruction.txt). |
| `before_ruff` | Where a safe edit changed a file, replace that starter file with this original to reconstruct the Airflow 2 input. |
| `reference`, `probes` | The hidden Airflow 3 replacement for `workflows.py` and the inputs used to test behavior. |
| `baseline`, `starter_result`, `reference_result` | Observation labels for the original in Airflow 2, the starter in Airflow 3 and the reference in Airflow 3. |
| `observations` | Distinct snapshots of loading, DAG IDs, tasks, downstream edges and either observed results or an exception. Identical observations share one label even when the source differs. |
| `sources` | One entry per distinct returned source within this workflow. Each links to its corrected observation. An `original` link records a different observation before the grading correction. |
| `sources.*.ruff`, `sources.*.checker` | Rule warnings on the submission as pairs of line number and rule code. Missing lists mean no warnings from that tool. |
| `sources.*.import_lines` | Import lines corresponding to the first missing module or symbol, recorded from the submitted Python syntax tree. |

For example, [t05](cases/t05.json) source `s1` appears five times. Its original observation `o3` records a template error. Its corrected observation `o1` contains the five filenames and trigger times that matched the Airflow 2 baseline.

The offline program reconstructs all 40 user prompts and grades 720 observations. It uses recorded groupings of identical code, scan findings and import locations. This dataset includes one worked submission in [g02](cases/g02.json). It omits client transcripts, the remaining generated files and the live evaluation environment. You can recompute grades, comparisons and charts, but you cannot independently rerun every submitted file or rescan its source here.

## Experimental design

Each of six fixed configurations submitted one file for each of 20 synthetic workflows, three times per condition. We randomized workflow order for each model and repetition and randomized condition order within each pair. We excluded 12 pilot submissions and two usage probes. All 720 scored requests returned without a service failure.

1. Apply Ruff 0.17.6 safe fixes with preview enabled and `AIR3,F401` selected. Run the same checks again to capture remaining diagnostics. Both conditions get this starter and the remaining diagnostics.
2. Append checker output only for `plus`. Three workflows received a specific rule, four got inventory notices alone, and 13 got an explicit `None.` under the extra heading.
3. Start a fresh session for each request with a 150-second limit. The model may change only `workflows.py`. It gets no tools, hidden scenarios, execution feedback or second attempt. Strip outer whitespace and a single surrounding code fence.
4. Evaluate reviewed files separately in isolated Airflow environments. Compare their results with the original inputs. Check the reference migrations and the starters as controls before interpreting differences.

| Client | Model names recorded by client | Settings |
| --- | --- | --- |
| Codex CLI 0.180.0-alpha.5.1 | `gpt-6.3-astra`, `gpt-6.2-sol` | Medium reasoning effort |
| Claude Code 2.1.287 | `claude-sonnet-5-5`, `claude-opus-5-5` | Medium effort |
| Ollama 0.40.21 | `gemma4:26b`, `gemma4:31b` | Thinking off, temperature 0.3, 8,192 context tokens, up to 3,000 output tokens, matching seeds within pairs |

Gemma seeds were 426000 + 10 × workflow number + repetition, plus 500 for scheduling workflows. These are the configurations observed during the study. System instructions, token accounting and inference varied by client. Fresh sessions can return different answers.

## What counts as a pass?

The study used Python 3.12.13, UTC, Jinja 3.1.6 and separate Airflow installations. Airflow 2.11.0 used common-sql 1.27.1. Airflow 3.4.0 used Task SDK 1.4.0, standard 1.21.0 and common-sql 2.4.0.

The grader stops at the first failure. It checks whether the DAGs load, whether each DAG and its downstream task edges match, whether the probe raises an exception, then whether the observed values equal the baseline. That yields `load`, `graph`, `execution`, `output` or `pass`. A pass covers only the paths exercised.

* **g01–g10** cover manual requests, routing, parameter validation, limits, trigger conditions and selected task calls. Manual probes use in-memory DAG runs. The data arrival gate tests all eight combinations of three inputs. The invoice probe uses an in-memory SQLite table named `charges` with columns `tenant`, `product` and `cents`.
* **t01–t10** step through historical runs with the Airflow timetable API. Each record pairs the earliest trigger time with the task's returned value. We requested historical catchup for the sweep and checked the DAG's own catchup flag separately. The t08 probe starts after a prior interval. The t06 and t09 probes also infer intervals for manual requests. The t04 and t07 cases include their SQLite setup.

We used no live scheduler, worker, customer code or external database. The probes simulate selected task contexts. Success here cannot establish production readiness.

## Correction and interpretation

A control showed that plain Jinja rejected a valid Airflow date filter. The revised evaluator supplied five Airflow date filters, timestamp keys, limited date macros and current execution context. We rechecked ten schedule references and ten starters, then replayed the 93 distinct scheduling sources representing 360 attempts. We kept the original expectations and generated code. Five GPT-6.3-Astra results on t05 changed from execution error to pass, two with Ruff alone and three with additional feedback.

For uncertainty, compute each workflow's average paired difference over its 18 pairs. Resample 20 whole workflows with replacement 20,000 times using Python's random seed 426. Report the 500th and 19,500th sorted estimates in percentage points. The interval describes sensitivity to this selection of workflows. It cannot estimate effects across all Airflow projects.

Only the three workflows with specific advice directly tested a rule recommendation. Both conditions passed 36 of 54 attempts there, with no split pairs. The inventory group passed 48 versus 49 of 72 and the no-finding group passed 171 versus 172 of 234. All ten split pairs came from these last two groups. The extra prompt text and run-to-run variation are plausible explanations even when no rule fired.

The 720 trials contain 236 distinct workflow and source combinations. In 196 pairs the two files were identical. For the separate review analysis we scanned each distinct combination once and mapped findings back to trials. Inventory notices do not count as rules. The import analysis requires an `invalid-sdk-import` diagnostic on a line importing the module or symbol named by the first load exception. This stricter match is why the count of diagnosed imports is smaller than the count of files with a warning.
