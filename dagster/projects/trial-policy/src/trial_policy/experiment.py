"""Run the five-step trial policy experiment with MiniLM and Claude."""

import argparse
import json
import os
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import dagster as dg
from trial_policy import models as llm
from trial_policy.components.policy_index_component import make_definitions
from trial_policy.policy import (
    HANDOFF,
    REFUNDS,
    TRIAL,
    duration,
    format_days,
    keyword_vectors,
    policy_days,
    prompt,
    snapshot,
    support,
)


def change_policy(root, revision, days, *, refund_days=7):
    source = {
        "version": revision,
        "docs": {
            TRIAL: "Free trial for new accounts\n\n"
            f"If you sign up for Kite & Key today, your free trial lasts {format_days(days)}.",
            REFUNDS: "Refunds\n\n"
            f"You can request a refund within {format_days(refund_days)} of a paid renewal.",
            "invitations.md": "Team invitations\n\nA link to join a workspace expires after 3 days.",
        },
    }
    (root / "help.json").write_text(
        json.dumps(source, sort_keys=True), encoding="utf-8"
    )


def refresh(definitions):
    sensor = definitions.resolve_sensor_def("policy_changed")
    with dg.build_sensor_context() as context:
        tick = sensor.evaluate_tick(context)
    if len(tick.run_requests) != 1:
        raise RuntimeError(f"Expected a refresh, received {tick.skip_message}")
    job = definitions.resolve_job_def("refresh_index")
    result = job.execute_in_process(
        raise_on_error=False,
        run_config={"loggers": {"console": {"config": {"log_level": "CRITICAL"}}}},
    )
    checks = result.get_asset_check_evaluations()
    if len(checks) != 1:
        failures = [e.message for e in result.all_events if e.is_step_failure]
        raise RuntimeError(f"Could not evaluate policy check. {failures}")
    (check,) = checks
    return {
        "run_id": result.run_id,
        "run_success": result.success,
        "sensor_request": tick.run_requests[0].tags["policy_revision"],
        "check": "Passed" if check.passed else "Failed",
        "check_name": check.check_name,
        "check_metadata": {key: item.value for key, item in check.metadata.items()},
        "materialized": [
            e.asset_key.to_user_string()
            for e in result.get_asset_materialization_events()
        ],
        "events": [
            {"step": e.step_key, "event": e.event_type_value}
            for e in result.all_events
            if e.step_key is not None
        ],
    }


def compare_guards(root):
    """Compare the same two known questions against the same published index."""
    defs = make_definitions(root, keyword_vectors)
    rows = []

    def record(stage):
        source = snapshot(root)
        index = json.loads((root / "index.json").read_bytes())
        for topic, page in (("Trial length", TRIAL), ("Refund window", REFUNDS)):
            whole = policy_days(source, index, page, per_page=False)
            scoped = policy_days(source, index, page, per_page=True)
            rows.append((stage, topic, whole, scoped))

    change_policy(root, "v1", 14)
    if not refresh(defs)["run_success"]:
        raise RuntimeError("The initial policy index failed to publish.")
    record("Original")

    change_policy(root, "v2", 14, refund_days=5)
    record("Refunds edited")
    if not refresh(defs)["run_success"]:
        raise RuntimeError("The updated policy index failed to publish.")
    record("Refreshed")
    return rows


def run(root, chat=None, *, trial_days=14):
    embed = keyword_vectors if chat is None else llm.embed
    defs = make_definitions(root, embed)
    records = []
    sources = {}

    def record(stage, *, update=False, guarded=False):
        status = refresh(defs) if update else {"run_id": None, "check": "No refresh"}
        reply = support(root, guarded, embed, chat)
        records.append(dict(stage=stage, **status, **reply))

    change_policy(root, "v1", 30)
    sources["v1"] = snapshot(root)
    record("baseline", update=True)

    change_policy(root, "v2", trial_days)
    sources["v2"] = snapshot(root)
    record("missed")

    # Deliberately import only the heading. Dagster should block publication.
    fault = root / "first_paragraph_only"
    fault.touch()
    record("blocked", update=True)
    record("guarded", guarded=True)

    fault.unlink()
    record("fixed", update=True, guarded=True)
    return {
        "question": llm.QUESTION,
        "model": llm.MODEL if chat is not None else None,
        "embedder": llm.EMBEDDER if chat is not None else "keyword counts",
        "options": llm.OPTIONS if chat is not None else {},
        "sources": sources,
        "records": records,
    }


def verify(trace, *, trial_days=14):
    """Return all differences from the hypothesis. Never rewrite an unexpected answer."""
    records = trace["records"]
    errors = []

    def expect(condition, label):
        if not condition:
            errors.append(label)

    first, missed, blocked, guarded, fixed = records
    for r, days in zip(records, [30, 30, 30, None, trial_days], strict=True):
        label = r["stage"]
        expect(
            r["source_sha256"] == trace["sources"][r["source_version"]]["sha256"],
            label + " source fingerprint",
        )
        if days is None:
            expect(
                not r["model_called"] and r["answer"] == HANDOFF and not r["messages"],
                "handoff without generation",
            )
            continue
        expect(duration(r["answer"]) == days, label + " answer duration")
        expect(
            r["citation"] == f"trial.md@{r['index_version']}"
            and f"[{r['citation']}]" in r["answer"],
            label + " citation",
        )
        expect(duration(r["passage"]) == days, label + " retrieved duration")
        if trace["model"] is None:
            expect(not r["model_called"] and not r["messages"], label + " local lookup")
        else:
            expect(
                r["model_called"]
                and r["completion"]["model"] == llm.MODEL
                and r["completion"]["stop_reason"] == "end_turn",
                label + " completed with requested model",
            )
            expect(
                r["messages"] == prompt(r["citation"], r["passage"]), label + " prompt"
            )
    expect(
        [r["stage"] for r in records]
        == ["baseline", "missed", "blocked", "guarded", "fixed"],
        "stage order",
    )
    expect(
        [r["guard_enabled"] for r in records] == [False, False, False, True, True],
        "guard sequence",
    )
    expect(
        blocked["source_sha256"] == guarded["source_sha256"] == fixed["source_sha256"],
        "same policy across repair",
    )
    expect(
        [r["source_days"] for r in records] == [30] + [trial_days] * 4,
        "policy sequence",
    )
    expect(len({r["index_sha256"] for r in records[:4]}) == 1, "old copy survived")
    expect(first["index_sha256"] != fixed["index_sha256"], "replaced search index")
    expect(
        [r["source_sha256"] == r["index_source_sha256"] for r in records]
        == [True, False, False, False, True],
        "source and index versions",
    )
    expect(
        first["passage"] == missed["passage"] == blocked["passage"]
        and first["messages"] == missed["messages"] == blocked["messages"],
        "identical stale input",
    )
    expect(
        blocked["check"] == "Failed"
        and not blocked["run_success"]
        and blocked["check_metadata"]["candidate_days"] is None
        and "search_index" not in blocked["materialized"]
        and not any(
            e["step"] == "search_index" and e["event"] == "STEP_START"
            for e in blocked["events"]
        ),
        "blocked publication",
    )
    for r in (first, fixed):
        expect(
            r["run_success"]
            and r["check"] == "Passed"
            and "search_index" in r["materialized"],
            r["stage"] + " publication",
        )
    return errors


def main(api_key=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("my-run"))
    args = parser.parse_args()
    if (args.output / "trace.json").exists():
        raise SystemExit("Choose a fresh --output folder to preserve the earlier run.")
    key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("Set ANTHROPIC_API_KEY for a live run.")
    environment = {"dagster": version("dagster"), "embedding_revision": llm.REVISION}
    with TemporaryDirectory(prefix="trial-") as work:
        trace = run(Path(work), llm.claude(key))
    trace.update(environment, recorded_at=datetime.now(UTC).isoformat())
    args.output.mkdir(exist_ok=True, parents=True)
    log = args.output / "trace.json"
    log.write_text(
        json.dumps(trace, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    errors = verify(trace)
    if errors:
        raise SystemExit(f"Unexpected results saved to {log}. Check {errors}")
    for row in trace["records"]:
        print(f"{row['stage']:10} | {row['check']:10} | {row['answer']}")
    print(f"All five scenarios verified. Saved the run to {log}.")


if __name__ == "__main__":
    main()
