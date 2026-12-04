"""A churn-model training pipeline that fails in two different ways.

1. `load_events` hits a flaky source. It fails twice, then succeeds, and
   Prefect retries it with backoff without you doing anything.
2. `train_model` for one segment finds its churn labels missing, because the
   label backfill for that segment hasn't landed. Retrying a few seconds later
   won't fix that, so `retry_condition_fn` stops Prefect from retrying it and
   the flow run fails.

Every task persists its result. When you retry the failed flow run once the
labels are there, the tasks that already finished load their results instead
of running again. Only the broken segment and the steps after it do real work.

`build_features` also caches across flow runs, keyed on its inputs and source,
so a fresh run reuses yesterday's features until they expire. Pass
`refresh_features=True` to rebuild them anyway.

`evaluate` publishes a table artifact under one key, so every run adds a
version of the metrics to the same history in the UI.

`python pipeline.py` serves the flow as the `train-churn-models/nightly`
deployment. `labels.py` seeds and backfills the churn labels.
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import timedelta
from pathlib import Path

from data import SEGMENTS, generate_events
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from prefect import flow, get_run_logger, task, unmapped
from prefect.artifacts import create_table_artifact
from prefect.cache_policies import INPUTS, TASK_SOURCE
from prefect.futures import wait
from prefect.runtime import flow_run
from prefect.tasks import exponential_backoff

STATE_DIR = Path(os.environ.get("DEMO_STATE_DIR", Path(__file__).parent / ".demo"))

# The demo data is small, so each step sleeps to stand in for what it costs on
# real data: minutes for the warehouse extract and the feature build. The
# ratios are what matter. DEMO_COST_SCALE=0 turns the sleeps off.
COST_SCALE = float(os.environ.get("DEMO_COST_SCALE", "1"))
STEP_SECONDS = {"load_events": 5.0, "build_features": 4.0, "train_model": 1.5}

FEATURES = [
    "seats",
    "sessions",
    "support_tickets",
    "days_since_login",
    "usage_per_seat_day",
]


def _simulate_cost(step: str) -> None:
    time.sleep(STEP_SECONDS[step] * COST_SCALE)


class SourceUnavailable(ConnectionError):
    """A transient failure: worth retrying."""


class BadTrainingData(ValueError):
    """A data problem: retrying the same input gives the same error."""


def retry_only_transient(task, task_run, state) -> bool:
    """Retry network-style errors, give up straight away on data errors."""
    try:
        state.result()
    except BadTrainingData:
        return False
    except Exception:
        return True
    return False


def _bump(counter: str) -> int:
    """Count calls across processes, so the demo fails the same way every time."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / f"{counter}.count"
    n = int(path.read_text()) + 1 if path.exists() else 1
    path.write_text(str(n))
    return n


@task(
    retries=3,
    retry_delay_seconds=exponential_backoff(backoff_factor=1),
    retry_jitter_factor=0.5,
    retry_condition_fn=retry_only_transient,
    persist_result=True,
    task_run_name="load-events",
)
def load_events(days: int) -> list[dict]:
    attempt = _bump("load_events")
    if attempt <= 2:
        time.sleep(COST_SCALE)  # the request hangs, then times out
        raise SourceUnavailable(f"event store timed out (attempt {attempt})")
    _simulate_cost("load_events")
    return generate_events(days)


@task(
    persist_result=True,
    # No RUN_ID in the key: any flow run with the same events and the same
    # code reuses these features for 12 hours.
    cache_policy=INPUTS + TASK_SOURCE,
    cache_expiration=timedelta(hours=12),
    task_run_name="features-{segment}",
)
def build_features(events: list[dict], segment: str) -> list[dict]:
    _bump(f"features-{segment}")
    _simulate_cost("build_features")
    days = max(e["days_since_login"] for e in events) or 1
    return [
        {
            **e,
            "usage_per_seat_day": e["sessions"] / (e["seats"] * days),
        }
        for e in events
        if e["segment"] == segment
    ]


def read_churn_labels(segment: str) -> dict[str, bool]:
    """Stand-in for a label table that another team backfills (see labels.py)."""
    path = STATE_DIR / "labels" / f"{segment}.json"
    return json.loads(path.read_text()) if path.exists() else {}


@task(
    retries=2,
    retry_delay_seconds=1,
    retry_condition_fn=retry_only_transient,
    persist_result=True,
    task_run_name="train-{segment}",
)
def train_model(features: list[dict], segment: str) -> dict:
    _bump(f"train-{segment}")
    labels = read_churn_labels(segment)
    missing = [r["account"] for r in features if r["account"] not in labels]
    if missing:
        raise BadTrainingData(
            f"{segment}: {len(missing)} of {len(features)} accounts have no churn label"
        )
    _simulate_cost("train_model")

    X = [[r[f] for f in FEATURES] for r in features]
    y = [labels[r["account"]] for r in features]
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.25, stratify=y, random_state=0
    )
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    model.fit(X_train, y_train)
    auc = roc_auc_score(y_test, model.predict_proba(X_test)[:, 1])

    coefficients = model[-1].coef_[0]
    return {
        "segment": segment,
        "accounts": len(features),
        "churn_rate": round(sum(y) / len(y), 3),
        "auc": round(float(auc), 3),
        "top_feature": max(zip(FEATURES, coefficients), key=lambda fc: abs(fc[1]))[0],
        "coefficients": {f: round(float(c), 3) for f, c in zip(FEATURES, coefficients)},
        "intercept": round(float(model[-1].intercept_[0]), 3),
    }


@task(persist_result=True, task_run_name="evaluate")
def evaluate(models: list[dict]) -> dict:
    _bump("evaluate")
    weakest = min(models, key=lambda m: m["auc"])
    if weakest["auc"] < 0.6 or math.isnan(weakest["auc"]):
        raise BadTrainingData(
            f"{weakest['segment']} model AUC {weakest['auc']} is below 0.6"
        )
    # Same key every run: the UI's Artifacts page shows this table's history,
    # one version per flow run, so you can see when a segment's numbers moved.
    create_table_artifact(
        key="churn-model-metrics",
        table=[
            {
                "flow_run": flow_run.get_name(),
                "segment": m["segment"],
                "accounts": m["accounts"],
                "churn_rate": m["churn_rate"],
                "auc": m["auc"],
                "top_feature": m["top_feature"],
            }
            for m in models
        ],
        description="Holdout AUC and churn rate per segment model",
    )
    return {m["segment"]: m["auc"] for m in models}


@task(persist_result=True, task_run_name="publish")
def publish(models: list[dict], scores: dict) -> str:
    _bump("publish")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    out = STATE_DIR / "models.json"
    out.write_text(json.dumps({"models": models, "auc": scores}, indent=2))
    return str(out)


def alert_on_failure(flow, flow_run, state):
    """Runs when the flow run fails. Swap the print for Slack, PagerDuty, etc."""
    print(
        f"ALERT: {flow.name} run '{flow_run.name}' ({flow_run.id}) is {state.name}: {state.message}"
    )


@flow(name="train-churn-models", on_failure=[alert_on_failure], log_prints=True)
def train_churn_models(days: int = 30, refresh_features: bool = False) -> str:
    logger = get_run_logger()
    events = load_events(days)

    features = build_features.with_options(refresh_cache=refresh_features).map(
        unmapped(events), SEGMENTS
    )
    # Let every segment finish, then raise the first failure, so a broken
    # segment fails the flow run without cutting the healthy ones short.
    trained = train_model.map(features, SEGMENTS)
    wait(trained)
    models = trained.result()

    scores = evaluate(models)
    path = publish(models, scores)
    logger.info("Published %d models to %s (AUC %s)", len(SEGMENTS), path, scores)
    return path


if __name__ == "__main__":
    # Creates the train-churn-models/nightly deployment and runs its flow runs
    # in subprocesses of this process. Add cron="0 3 * * *" to schedule it.
    train_churn_models.serve(name="nightly", tags=["ml", "churn"])
