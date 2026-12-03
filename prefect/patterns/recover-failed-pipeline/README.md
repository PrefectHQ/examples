# Recover failed pipeline steps and inspect run history

Targets Prefect 3.9.5 and Python 3.12+.

A churn-model training flow that fails in the two ways production pipelines usually do, and the Prefect features that get you from the failure back to a finished run:

| What goes wrong | What Prefect does | Where |
| --- | --- | --- |
| The event store times out twice | Task retries with exponential backoff and jitter, no code in the task | `load_events` in [`pipeline.py`](pipeline.py) |
| The enterprise segment has no churn labels yet | `retry_condition_fn` skips pointless retries on a data error, the flow run fails, and an `on_failure` hook fires | `train_model`, `alert_on_failure` |
| You need to know what broke and what already finished | Run history from the Python client: failed runs, task runs with attempt counts, the state timeline, and `POST /flow_runs/history` counts | [`history.py`](history.py) |
| The labels land and you rerun | `prefect flow-run retry` reruns the same flow run. Finished tasks load their persisted results; only the enterprise model, `evaluate` and `publish` execute | [`main.py`](main.py) |

## Run it

Needs [uv](https://docs.astral.sh/uv/). No Prefect server or account: the demo uses a throwaway Prefect home in `.prefect/` and an ephemeral local API.

```bash
uv run python main.py
```

It runs the pipeline with missing labels, prints the failed run's history, retries the same flow run, prints the history again and checks how many times each step really ran:

```
  flow attempt  task run               state      tries
             1  load-events            Completed      3
             1  train-enterprise       Failed         1
             ...
             2  load-events            Cached         1
             2  train-self-serve       Cached         1
             2  train-mid-market       Cached         1
             2  train-enterprise       Completed      1
             2  evaluate               Completed      1
             2  publish                Completed      1
```

## Run it step by step

```bash
export PREFECT_HOME=$PWD/.prefect
BREAK_SEGMENT=enterprise uv run python pipeline.py     # fails on the enterprise model
uv run prefect flow-run ls --state-type FAILED          # find the run
uv run python history.py                                # what failed, what finished
uv run prefect flow-run retry <flow-run-id> --entrypoint pipeline.py:train_churn_models
uv run python history.py <flow-run-id>
```

To see the same runs in the Prefect UI, start a server with `uv run prefect server start` in another terminal and `export PREFECT_API_URL=http://127.0.0.1:4200/api` before running the commands. With a deployment, the Retry button on a failed flow run in the UI does what `prefect flow-run retry` does here, and a worker picks it up.

## Why the retry skips finished work

Each task sets `persist_result=True` and uses the default cache policy, which keys on the task's inputs, its source code and the flow run ID. Retrying a flow run keeps its ID, so a task that already completed finds its cached result and enters a `Cached` state instead of running. A new flow run gets a new ID and recomputes everything. Flow-level `retries=` on `@flow` reuses results the same way.

If the bad output came from a step that *completed*, a retry would load that bad result from cache. Change the step's code (the cache key includes its source) or run with `refresh_cache=True` on that task to recompute it.

Not included: deployments, workers, work pools, Prefect Cloud automations or a real model.
