"""Run a controlled five-step experiment and save the evidence before verifying it."""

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
from trial_policy.policy import HANDOFF, TRIAL, duration, snapshot, support
from trial_policy.replay import render


def change_policy(root, revision, days):
    source = {
        "version": revision,
        "docs": {
            TRIAL: "Free trial for new accounts\n\n"
            f"If you sign up for Kite & Key today, your free trial lasts {days} days.",
            "refunds.md": "Refunds\n\nYou can request a refund within 7 days of a paid renewal.",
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
        "sensor_request": tick.run_requests[0].run_key,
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


def run(root, chat, embed=llm.embed):
    defs = make_definitions(root, embed)
    records = []
    sources = {}

    def record(stage, title, explanation, *, update=False, guarded=False):
        status = refresh(defs) if update else {"run_id": None, "check": "No refresh"}
        reply = support(root, guarded, embed, chat)
        records.append(
            dict(stage=stage, title=title, explanation=explanation, **status, **reply)
        )
        print(f"{stage:10} | {status['check']:10} | {reply['answer']}", flush=True)

    change_policy(root, "v1", 30)
    sources["v1"] = snapshot(root)
    record(
        "baseline",
        "How long do I get?",
        "Kite & Key offers a 30-day trial. Its support app searches three help pages and "
        "gives the closest match to the AI.",
        update=True,
    )

    change_policy(root, "v2", 14)
    sources["v2"] = snapshot(root)
    record(
        "missed",
        "I shortened the trial to 14 days.",
        "I changed the help page and deliberately skipped the search update. "
        "A new customer asks the same question.",
    )

    fault = root / "first_paragraph_only"
    fault.touch()
    record(
        "blocked",
        "Dagster caught the mistake. Now what?",
        "I made the importer keep only the first paragraph. The trial length disappeared. "
        "Dagster blocked the update, so the app could still search the old copy.",
        update=True,
    )
    record(
        "guarded",
        "What if we check before we answer?",
        "I added a version check to the support app. The help page and the search copy "
        "disagree, so the app sends a fallback message without calling the AI.",
        guarded=True,
    )

    fault.unlink()
    record(
        "fixed",
        "Same question. Same model.",
        "I fixed the importer. Dagster checked the full text and published a new search "
        "copy. The app checked the versions again.",
        update=True,
        guarded=True,
    )
    return {
        "question": llm.QUESTION,
        "model": llm.MODEL,
        "embedder": llm.EMBEDDER,
        "options": llm.OPTIONS,
        "sources": sources,
        "records": records,
    }


def verify(trace):
    """Return all differences from the hypothesis. Never rewrite an unexpected answer."""
    records = trace["records"]
    errors = []

    def expect(condition, label):
        if not condition:
            errors.append(label)

    first, missed, blocked, guarded, fixed = records
    for r, days in zip(records, [30, 30, 30, None, 14], strict=True):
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
        expect(
            r["completion"]["model"] == llm.MODEL
            and r["completion"]["stop_reason"] == "end_turn",
            label + " completed with requested model",
        )
        expect(
            r["model_called"] and duration(r["answer"]) == days,
            label + " answer duration",
        )
        expect(
            r["citation"] == f"trial.md@{r['index_version']}"
            and f"[{r['citation']}]" in r["answer"],
            label + " citation",
        )
        expect(duration(r["passage"]) == days, label + " retrieved duration")
        expect(
            r["messages"][0]["content"] == llm.SYSTEM
            and r["messages"][1]["content"].endswith(llm.QUESTION),
            label + " prompt",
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
        [r["source_days"] for r in records] == [30, 14, 14, 14, 14], "policy sequence"
    )
    expect(len({r["index_sha256"] for r in records[:4]}) == 1, "old copy survived")
    expect(first["index_sha256"] != fixed["index_sha256"], "replaced search index")
    expect(
        [r["source_sha256"] == r["index_source_sha256"] for r in records]
        == [True, False, False, False, True],
        "source and index versions",
    )
    expect(
        first["messages"] == missed["messages"] == blocked["messages"],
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
    if (args.output / "index.html").exists() or (args.output / "trace.json").exists():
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
    (args.output / "index.html").write_text(render(trace), encoding="utf-8")
    print(f"All five scenarios verified. Open {args.output / 'index.html'}")


if __name__ == "__main__":
    main()
