"""Watch an existing copy pipeline without triggering it a second time."""

import os
from datetime import UTC, datetime, timedelta

from azure.identity import DefaultAzureCredential
from azure.mgmt.datafactory import DataFactoryManagementClient
from azure.mgmt.datafactory.models import RunFilterParameters, RunQueryFilter

import dagster as dg
from revenue.report import (
    all_providers_reported,
    daily_revenue,
    delivery_rows,
    published_report,
)


def run_config(delivery_id: str) -> dict:
    return {"ops": {"daily_revenue": {"config": {"delivery_id": delivery_id}}}}


def completed_copies(runs, pipeline, after, before, log):
    token = None
    while True:
        page = runs.query_by_factory(
            os.environ["ADF_RESOURCE_GROUP"],
            os.environ["ADF_FACTORY"],
            RunFilterParameters(
                last_updated_after=after,
                last_updated_before=before,
                continuation_token=token,
                filters=[
                    RunQueryFilter(
                        operand="PipelineName", operator="Equals", values=[pipeline]
                    )
                ],
            ),
        )
        for run in page.value:
            if run.pipeline_name != pipeline:
                continue
            if run.status == "Succeeded":
                yield dg.RunRequest(
                    run_key=run.run_id,
                    tags={"adf_run_id": run.run_id},
                    run_config=run_config(run.run_id),
                )
            elif run.status in {"Failed", "Cancelled"}:
                log.warning(
                    "ADF run %s ended %s. Check Monitor in ADF.", run.run_id, run.status
                )
        token = page.continuation_token
        if not token:
            break


class AdfDelivery(dg.Component, dg.Model, dg.Resolvable):
    """One externally scheduled ADF pipeline feeds one checked report."""

    def build_defs(self, context: dg.ComponentLoadContext) -> dg.Definitions:
        report_job = dg.define_asset_job("report_job")

        @dg.sensor(job=report_job, minimum_interval_seconds=60)
        def watch_adf(context: dg.SensorEvaluationContext):
            before = datetime.now(UTC)
            # First tick inspects the past hour. Overlap handles late status updates.
            after = (
                datetime.fromisoformat(context.cursor) - timedelta(minutes=5)
                if context.cursor
                else before - timedelta(hours=1)
            )
            pipeline = os.environ["ADF_PIPELINE"]
            with (
                DefaultAzureCredential() as credential,
                DataFactoryManagementClient(
                    credential, os.environ["AZURE_SUBSCRIPTION_ID"]
                ) as client,
            ):
                requests = list(
                    completed_copies(
                        client.pipeline_runs,
                        pipeline,
                        after,
                        before,
                        context.log,
                    )
                )
            context.update_cursor(before.isoformat())
            if not requests:
                return dg.SkipReason(
                    f"No successful runs for {pipeline} from {after.isoformat()} to {before.isoformat()}."
                )
            return requests

        return dg.Definitions(
            assets=[daily_revenue, published_report],
            asset_checks=[all_providers_reported],
            jobs=[report_job],
            sensors=[watch_adf],
            # Apply the same execution model to UI selections and the sensor job.
            executor=dg.in_process_executor,
            resources={"delivery_rows": delivery_rows},
        )
