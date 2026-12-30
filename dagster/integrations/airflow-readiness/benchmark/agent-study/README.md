# Can a second review rescue an Airflow migration?

A restore workflow takes a storage bucket from the run configuration. Both proposed corrections loaded in Airflow 3.4. The first tried to read `ti.dag_run` and raised an attribute error when the task ran. The second read `dag_run` from the task context and returned the expected bucket in all three tests.

That was one of two additional corrections that passed with checker feedback. The date-sensitive cases were harder. In the weekly settlement example, both corrections loaded and both still returned **zero merchants** for a week with orders from two merchants.

[Scenario inputs and expected outputs](scenarios.json) · [Results by scenario](outcomes.csv) · [Separate 100-project source scan](../pilot-100/README.md)

## First attempts and retries

We tested 20 synthetic migrations. Each agent received the same starter code after Ruff's safe fixes and the same remaining Ruff diagnostics. One group also saw the readiness checker's advice. Each cell below counts proposals that preserved the workflow graph and passed the scenario's behavior checks.

| Attempt | Ruff | Ruff plus checker |
| --- | ---: | ---: |
| Codex, first try | 20/20 | 20/20 |
| Gemma 4 26B, first try | 5/20 | 6/20 |
| Gemma 4 26B, retry of the same failed proposals | 2/15 | 4/15 |

![Outcomes for all 20 migrations. The two additional successful retries both came from the compatibility tests.](paired.svg)

For Gemma's first attempts, two cases passed only with the checker and one passed only with Ruff. In that last case the checker had no additional findings. The agent still changed a working import. Codex passed every initial case, leaving no eligible retry.

We gave both retry groups **the same 15 unsuccessful Ruff-only proposals**. Each received a fresh Ruff scan of the submitted code and a generic failure notice. Only the second group saw the rescanned checker findings. Eleven of the 15 had extra notes. Neither group saw test output or reference answers.

- Both groups fixed the optional-source join and the closing timestamp control.
- With checker feedback, two more passed. The restore example above isolated the task context issue. The downstream marker case also involved an incorrect import, so we cannot separate the two fixes.
- Eleven cases failed both ways. On the 45-minute ingestion schedule, both revisions triggered at 00:00 instead of 00:45. The only schedule case that passed on retry already worked before the agent edited it.

## What the experiment changed

The agents repeatedly proposed invalid imports such as `from airflow.dag import DAG`. We validated seven exact module and symbol pairs against the installed Airflow 3.4.0 package and added a check for them. For example, use `from airflow.sdk import DAG`. We also clarified the timetable guidance. An agent had passed a deployment setting to the DAG constructor.

Across the 110 proposals, 25 failed to load. Before the new rule, 3 of these carried a blocker in the combined scan. Rescanning with the new rule raised that count to 24. Deduplicating identical submitted files gives 2 of 21 before and 20 of 21 after. The remaining miss was the invalid constructor argument. No blocker appeared on any of the 57 passing proposals. Review warnings can still appear on working code.

**These are regression results on the same examples used to design the rule.** The agents never saw the later change. This cannot establish that the new advice would improve their work or that the same detection rate applies elsewhere.

## How to read the evidence

- The 20 scenarios span ten compatibility and ten schedule or data cases. They include intentionally risky patterns and safe controls. Five already passed after Ruff's safe edits. These are small synthetic projects, separate from the public repositories.
- We matched each original Airflow 2.11.0 workflow against a corrected 3.4.0 reference before the trials. We froze the expected results and kept them hidden. We used Python 3.12, UTC, Ruff 0.17.6 with `AIR3,F401` in preview mode and checker revision `cc48991`. The later import checks are in `d2d545b`.
- Each trial used a fresh prompt with one file to return. Agents could read the supplied source and diagnostics. They could not use tools, run tests or search the web. We alternated the order of the two conditions. Codex CLI used its default model with medium effort. The CLI did not report a model ID. Local Gemma 4 26B used the same seed within each pair. Service authentication failures received no scores.
- We reviewed the responses, pinned their hashes and evaluated each file offline in a fresh process. Airflow's DagBag loaded the workflows. We checked IDs, task dependencies and selected behavior using timetable calls, rendered SQL against SQLite, task callables and sample run configurations. The probes exercise fixed dates, including leap day and weekends. They do not simulate a live scheduler, managed deployments or production traffic.
- In the CSV, `pass` means all tested expectations matched. `load` means the workflow failed to load, `execution` means the probe could not complete and `output` means an observed value or setting changed. Blank retry cells mean no retry was needed. The earlier 24-attempt pilot is excluded.
- **One attempt per condition per scenario** makes these exploratory results. The cases share patterns. A small difference is insufficient evidence of a general advantage. Before expanding the study, test unseen workflows and measure the time and effort needed to verify real outputs.
