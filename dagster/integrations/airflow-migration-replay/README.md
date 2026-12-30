# Replay an Airflow to Dagster migration after downtime

**Original experiment** · Apache Airflow 2.11.0 → Dagster 1.13.35 on Python 3.12

**Offline replay** · Python 3.11–3.14, standard library only

At 10:00 UTC, which 115 minutes should a job process? Six migrations of the same workflow reproduced all eight historical windows. After simulated downtime, five returned **08:05–10:00**. Airflow returned **06:25–08:20**. Both ranges last 115 minutes, but they share only 15.

## Run the replay

From the repository root, run the following commands.

```sh
cd dagster/integrations/airflow-migration-replay
python3 main.py
python3 -m unittest -v
```

Open [timeline.html](timeline.html) locally in a browser. Select **10:15:00**, then **10:15:01**. Switch between the six saved migrations and try a fresh start without a previous batch. The chart embeds the observed ranges and works offline.

[main.py](main.py) calculates both scheduling rules, checks them against the recorded ranges and recomputes the 30 final verdicts from saved observations. It exits successfully if the results agree, including the five expected misses. No agent credentials, network, containers or orchestration services are needed. The replay never executes generated submissions or starts new agent sessions.

## Why the restart mattered

[The original workflow](tasks/t08.md) had two streams. Drift processes a backlog every 73 minutes. Station has a 115-minute interval and `catchup=False`. Both streams replayed four batches from a saved cursor, the end of the last processed period. The restart test went back to those same cursors and switched to live planning at 10:00 UTC on January 1, 2026.

The previous station batch ended at 01:54. Five generated planners ended the next interval at the restart time. For this particular Airflow timetable, the clock first rounds down to a multiple of the interval since the Unix epoch. At 10:00 the last such boundary was 08:20. Stepping back 115 minutes gives 06:25. The two calculations agree exactly on a boundary.

| Restart UTC | Original interval | Interval ending at restart | Migrations matching Airflow |
| --- | --- | --- | ---: |
| 10:00:00 | 06:25:00–08:20:00 | 08:05:00–10:00:00 | 1/6 |
| 10:14:59 | 06:25:00–08:20:00 | 08:19:59–10:14:59 | 1/6 |
| 10:15:00 | 08:20:00–10:15:00 | 08:20:00–10:15:00 | 6/6 |
| 10:15:01 | 08:20:00–10:15:00 | 08:20:01–10:15:01 | 1/6 |

Only the 10:00 check with the saved cursor contributed to the pilot score. [The 56 follow-up observations](data/restarts.csv) cover six saved submissions and one correct control at four times, each with and without a previous batch. Both cursor states gave the same results. These are repeated probes of one scheduling rule.

When checking a migration, use the original timetable to get expected release times and interval endpoints. Exercise an off-boundary restart from the last completed batch, then test either side of the next boundary. Other timetables can use different rules.

## Results

The first column links to each exact prompt, synthetic source files and independent checks. The last column links to the Airflow baseline, normalized observations from all six final submissions and the two controls.

| Task | Codex | Claude Code | Passed | Evidence |
| --- | ---: | ---: | ---: | --- |
| [G02 · Manual refund overrides](tasks/g02.md) | 3/3 | 3/3 | 6/6 | [Counts and cents](data/g02.json) |
| [G06 · Branching and injected failure](tasks/g06.md) | 3/3 | 3/3 | 6/6 | [36 route traces](data/g06.json) |
| [T04 · 26-hour claims batches](tasks/t04.md) | 3/3 | 3/3 | 6/6 | [Leap day and empty batch](data/t04.json) |
| [T08 · Two streams at cutover](tasks/t08.md) | 1/3 | 0/3 | 1/6 | [Replay and live ranges](data/t08.json) |
| [T10 · One-time bootstrap](tasks/t10.md) | 3/3 | 3/3 | 6/6 | [Launch and repeat](data/t10.json) |
| **Total** | **13/15** | **12/15** | **25/30** | [All 30 trials](data/trials.csv) |

All 30 submissions loaded. The only missed check was `batch_station_live`. G06 deliberately failed a shipping step in each submission. All six runs stopped before archive, as required.

## How the pilot worked

We selected five synthetic workflows from a prior set of 20 after seeing earlier results. For each workflow, Codex and Claude Code each had three fresh sessions, medium reasoning effort, identical inputs and up to 300 seconds. The first round used a fixed order. Later rounds used the same shuffled order for both clients. No session timed out. No Claude Code session reached its additional $1.50 equivalent usage limit.

Each agent could run commands, inspect installed libraries, test and replace `solution.py` in an offline project. Only its final file and the original project inputs went to an independent evaluator. Agents had no access to expected answers or grading feedback. The T08 prompt explicitly named the Airflow timetable to preserve.

The evaluator validated Dagster definitions, checked job names and ran local jobs with `execute_in_process`. A fixed clock drove the submitted planning functions. Airflow supplied baseline outputs, including a separate live timetable probe with its clock fixed. Every required check had to pass. The evaluator accepted five correct controls and rejected five deliberately broken ones. A receipt parser needed a fix before grading the first Codex submission. The original submission was retained and the assignments, prompts and checks stayed unchanged.

[Trial IDs](data/trials.csv) join the case, client and repetition to the JSON observations. Codex requested `gpt-6.2-sol` and the served ID was unconfirmed. Claude Code reported `claude-sonnet-5-6`. Elapsed seconds exclude grading. Scheduled outputs pair the release time with the job result. The restart CSV expands each station range into start and end columns, with release time equal to the end. A blank cursor means a fresh start.

## Limits

- Three attempts per client on five selected workflows cannot establish a client ranking or compare migration with an Airflow 3 upgrade.
- The scheduling functions were written for this exercise. We tested local jobs and time ranges. The experiment measured neither a deployed scheduler nor production data loss.
- Three passing submissions still read settings from the original `workflows.py` file (Codex T04 run 3 and T10 runs 1 and 3). The prompt allowed this. Removal of legacy files needs its own test.
- The public evidence supports re-scoring and reproducing the interval calculation. It omits session logs, generated implementations and the original execution environment. A fresh execution of those implementations is outside this example.
