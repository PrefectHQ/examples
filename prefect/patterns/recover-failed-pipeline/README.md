# Recover failed pipeline steps and inspect run history

Targets Prefect 3.9.5 and Python 3.12+.

A churn-model training flow, served as a deployment, that fails in the two ways production pipelines usually do, and the Prefect features that get you from the failure back to a finished run:

| What goes wrong | What Prefect does | Where |
| --- | --- | --- |
| The event store times out twice | Task retries with exponential backoff and jitter, no code in the task | `load_events` in [`pipeline.py`](pipeline.py) |
| The enterprise segment has no churn labels yet | `retry_condition_fn` skips pointless retries on a data error, the flow run fails, and an `on_failure` hook fires | `train_model`, `alert_on_failure` |
| You need to know what broke and what already finished | Run history from the Python client: failed runs, task runs with attempt counts, the state timeline, `POST /flow_runs/history` counts, and the versions of a metrics artifact | [`history.py`](history.py) |
| The labels land and you rerun | `prefect flow-run retry` reschedules the same flow run on the deployment. Finished tasks load their persisted results; only the enterprise model, `evaluate` and `publish` execute | [`main.py`](main.py) |
| Tomorrow's run starts | `build_features` caches across runs on its inputs and source, so a new run reuses the features and retrains the models on new labels | `build_features` |
| The features need rebuilding anyway | The `refresh_features` parameter sets `refresh_cache=True` on `build_features` | `train_churn_models` |

`evaluate` writes its metrics to a table artifact with a fixed key, `churn-model-metrics`, so every run adds a version to the same history in the UI.

## Run it

Needs [uv](https://docs.astral.sh/uv/). No Prefect account: the demo starts its own Prefect server on port 4231 with a throwaway Prefect home in `.prefect/`, and stops it at the end.

```bash
uv run python main.py
uv run python main.py --keep-server   # leave the UI up at http://127.0.0.1:4231
```

It serves the deployment, then runs four flow runs and prints the run history between them:

1. A run that fails on the missing enterprise labels, after retrying the flaky source twice.
2. A retry of that same flow run once the labels land. Six tasks load from cache, three execute.
3. The next day's run with new labels. The features load from the cross-run cache, the models retrain.
4. A run with `refresh_features=True`, which rebuilds the features.

At the end it checks how many times each step really executed, and exits non-zero if that changes.

Set `DEMO_PREFECT_PORT` if 4231 is taken.

## Run it step by step

```bash
export PREFECT_HOME=$PWD/.prefect PREFECT_API_URL=http://127.0.0.1:4200/api
uv run prefect server start                                   # terminal 1, UI at http://127.0.0.1:4200
uv run python labels.py --all-but enterprise
uv run python pipeline.py                                     # terminal 2: serves train-churn-models/nightly
uv run prefect deployment run train-churn-models/nightly --watch   # fails on enterprise
uv run python history.py                                      # what failed, what finished
uv run python labels.py enterprise                            # the backfill lands
uv run prefect flow-run retry <flow-run-id>                   # or Retry in the UI
uv run python history.py <flow-run-id>
uv run python labels.py --as-of 2 self-serve mid-market enterprise
uv run prefect deployment run train-churn-models/nightly --watch   # features cached
uv run prefect deployment run train-churn-models/nightly -p refresh_features=true --watch
```

`serve()` runs flow runs in subprocesses of the serving process. In production you'd deploy to a work pool and run a worker on Kubernetes, ECS or a VM; `prefect flow-run retry` and the Retry button behave the same way there.

## Why the retry skips finished work

Each task sets `persist_result=True`. With the default cache policy, a task's cache key is built from its inputs, its source code and the flow run ID. Retrying a flow run keeps its ID, so a task that already completed finds its cached result and enters a `Cached` state instead of running. A new flow run gets a new ID and recomputes those tasks. Flow-level `retries=` on `@flow` reuses results the same way.

`build_features` uses `INPUTS + TASK_SOURCE` instead, with a 12-hour `cache_expiration`, so its results are reused across flow runs as long as the events and the code are the same.

If the bad output came from a step that *completed*, a retry would load that bad result from cache. Change the step's code (the cache key includes its source) or run it with `refresh_cache=True`.

Not included: work pools and workers, Prefect Cloud, automations or a real model.
