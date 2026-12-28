"""Run the three local CSVs. An expected failed check is part of this demo."""

import argparse

from dagster_azure.blob import (
    AzureBlobStorageAnonymousCredential,
    AzureBlobStorageResource,
)
from revenue.adf_delivery import run_config
from revenue.definitions import build_definitions

import dagster as dg


def business_date(example):
    return "2026-01-05" if example == "complete" else "2026-01-06"


def local_definitions():
    # Never use a live account for the fixture demo, even in a configured shell.
    return build_definitions(
        AzureBlobStorageResource(
            account_url="", credential=AzureBlobStorageAnonymousCredential()
        )
    )


def job():
    return local_definitions().resolve_job_def("report_job")


def run(report_job, instance, delivery_id):
    result = report_job.execute_in_process(
        instance=instance,
        partition_key=business_date(delivery_id),
        run_config={
            **run_config(delivery_id).to_config_dict(),
            "loggers": {"console": {"config": {"log_level": "CRITICAL"}}},
        },
        tags={"delivery": delivery_id},
        raise_on_error=False,
    )
    checks = result.get_asset_check_evaluations()
    if len(checks) != 1:
        for failure in result.get_step_failure_events():
            print(failure.event_specific_data.error)
        raise RuntimeError(f"Expected a provider check. Inspect run {result.run_id}.")
    check = checks[0]
    published = any(
        event.asset_key == dg.AssetKey("published_report")
        for event in result.get_asset_materialization_events()
    )
    if result.success != check.passed or published != check.passed:
        raise RuntimeError(f"Unexpected report outcome. Inspect run {result.run_id}.")
    values = {key: item.value for key, item in check.metadata.items()}
    print(
        f"{delivery_id:18} {values['subtotal']:>7}    missing: {values['missing']:12}    "
        f"report: {'published' if published else 'blocked'}"
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--persist", action="store_true", help="Keep runs in DAGSTER_HOME for the UI"
    )
    args = parser.parse_args()
    report_job = job()
    with (
        dg.DagsterInstance.get() if args.persist else dg.DagsterInstance.ephemeral()
    ) as instance:
        for name in ("complete", "missing-provider", "restored"):
            result = run(report_job, instance, name)
            if result.success != (name != "missing-provider"):
                raise SystemExit(f"Unexpected outcome for {name}")
