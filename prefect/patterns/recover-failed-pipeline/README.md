# Recover failed pipeline steps and inspect run history

Targets Prefect 3.9.5 and Python 3.12+.

A churn-model training flow, served as a deployment, that trains a scikit-learn logistic regression per customer segment on synthetic usage data ([`data.py`](data.py)). It fails in the two ways production pipelines usually do. These are the Prefect features that get you from the failure back to a finished run:

| What goes wrong | What Prefect does | Where |
| --- | --- | --- |
| The event store times out twice | Task retries with exponential backoff and jitter, no code in the task | `load_events` in [`pipeline.py`](pipeline.py) |
| The enterprise segment has no churn labels yet | `retry_condition_fn` skips pointless retries on a data error, the flow run fails, and an `on_failure` hook fires | `train_model`, `alert_on_failure` |
| You need to know what broke and what already finished | Run history from the Python client: failed runs, task runs with attempt counts and run times, the state timeline, `POST /flow_runs/history` counts, and the versions of a metrics artifact | [`history.py`](history.py) |
| The labels land and you rerun | `prefect flow-run retry` reschedules the same flow run on the deployment. Finished tasks load their persisted results; only the enterprise model, `evaluate` and `publish` execute | [`main.py`](main.py) |
| Tomorrow's run starts | `build_features` caches across runs on its inputs and source, so a new run reuses the features and retrains the models on new labels | `build_features` |
| The features need rebuilding anyway | The `refresh_features` parameter sets `refresh_cache=True` on `build_features` | `train_churn_models` |

`evaluate` fails the run if any segment's holdout AUC is below 0.6, then writes the metrics (churn rate, AUC, top feature) to a table artifact with a fixed key, `churn-model-metrics`, so every run adds a version to the same history in the UI.

The data is small, so each step sleeps to stand in for what it would cost on real data: 5 seconds for the extract, 4 per feature build, 1.5 per model. The ratios are what matter. Set `DEMO_COST_SCALE=0` to turn the sleeps off, or raise it to exaggerate them.

## Run it

Needs [uv](https://docs.astral.sh/uv/). No Prefect account: the demo starts its own Prefect server on port 4231 with a throwaway Prefect home in `.prefect/`, and stops it at the end.

```bash
uv run python main.py
uv run python main.py --keep-server   # leave the UI up at http://127.0.0.1:4231/v2
```

It serves the deployment, then runs four flow runs and prints the run history between them:

1. A run that fails on the missing enterprise labels, after retrying the flaky source twice.
2. A retry of that same flow run once the labels land. Six tasks load from cache, three execute.
3. The next day's run with new labels. The features load from the cross-run cache, the models retrain.
4. Day 3, with new labels and `refresh_features=True`, which rebuilds the features.

At the end it prints the wall-clock time of each attempt, checks how many times each step really executed, and exits non-zero if that changes:

```
Wall-clock time per attempt:
  first run, fails on enterprise      15.9s  7 of 7 task runs executed
  retry of the first run               1.9s  3 of 9 task runs executed
  next day, features from cache        6.9s  6 of 9 task runs executed
  day 3, features rebuilt             10.9s  9 of 9 task runs executed
```

If something already answers on port 4231 (say, a server you left up with `--keep-server`), the demo stops before it deletes anything, so that server's run history stays available in the UI. Stop the old server, or set `DEMO_PREFECT_PORT` to run on another port. A demo on another port keeps its Prefect home and state in `.prefect-<port>/` and `.demo-<port>/`, so it never touches the first one.

## Run it step by step

```bash
export PREFECT_HOME=$PWD/.prefect PREFECT_API_URL=http://127.0.0.1:4200/api
uv run prefect server start                                   # terminal 1, UI at http://127.0.0.1:4200/v2
uv run python labels.py --all-but enterprise
uv run python pipeline.py                                     # terminal 2: serves train-churn-models/nightly
uv run prefect deployment run train-churn-models/nightly --watch   # fails on enterprise
uv run python history.py                                      # what failed, what finished
uv run python labels.py enterprise                            # the backfill lands
uv run prefect flow-run retry <flow-run-id>                   # or Retry in the UI
uv run python history.py <flow-run-id>
uv run python labels.py --as-of 2 self-serve mid-market enterprise
uv run prefect deployment run train-churn-models/nightly --watch   # features cached
uv run python labels.py --as-of 3 self-serve mid-market enterprise
uv run prefect deployment run train-churn-models/nightly -p refresh_features=true --watch
```

`serve()` runs flow runs in subprocesses of the serving process. In production you'd deploy to a work pool and run a worker on Kubernetes, ECS or a VM; `prefect flow-run retry` and the Retry button behave the same way there.

## Why the retry skips finished work

Each task sets `persist_result=True`. With the default cache policy, a task's cache key is built from its inputs, its source code and the flow run ID. Retrying a flow run keeps its ID, so a task that already completed finds its cached result and enters a `Cached` state instead of running. A new flow run gets a new ID and recomputes those tasks. Flow-level `retries=` on `@flow` reuses results the same way.

`build_features` uses `INPUTS + TASK_SOURCE` instead, with a 12-hour `cache_expiration`, so its results are reused across flow runs as long as the events and the code are the same.

If the bad output came from a step that *completed*, a retry would load that bad result from cache. Change the step's code (the cache key includes its source) or run it with `refresh_cache=True`.

Not included: work pools and workers, Prefect Cloud, automations or real data.
