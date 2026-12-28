"""Watch an existing copy pipeline without triggering it a second time."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from azure.identity import DefaultAzureCredential
from azure.mgmt.datafactory import DataFactoryManagementClient
from azure.mgmt.datafactory.models import RunFilterParameters, RunQueryFilter

import dagster as dg
from revenue.report import DAYS, Delivery, daily_revenue, published_report


class DataFactory(dg.ConfigurableResource):
    subscription_id: str
    resource_group: str
    factory: str
    pipeline: str

    @contextmanager
    def client(self):
        with (
            DefaultAzureCredential() as credential,
            DataFactoryManagementClient(credential, self.subscription_id) as client,
        ):
            yield client

    def runs(self, after: datetime, before: datetime):
        token = None
        with self.client() as client:
            while True:
                page = client.pipeline_runs.query_by_factory(
                    self.resource_group,
                    self.factory,
                    RunFilterParameters(
                        last_updated_after=after,
                        last_updated_before=before,
                        continuation_token=token,
                        filters=[
                            RunQueryFilter(
                                operand="PipelineName",
                                operator="Equals",
                                values=[self.pipeline],
                            )
                        ],
                    ),
                )
                yield from page.value
                token = page.continuation_token
                if not token:
                    break


def run_config(delivery_id: str) -> dg.RunConfig:
    return dg.RunConfig(ops={"daily_revenue": Delivery(delivery_id=delivery_id)})


report_job = dg.define_asset_job(
    "report_job", selection=dg.AssetSelection.assets(daily_revenue, published_report)
)


@dg.sensor(job=report_job, minimum_interval_seconds=60)
def watch_adf(context: dg.SensorEvaluationContext, adf: DataFactory):
    before = datetime.now(UTC)
    # First tick inspects the past hour. Overlap handles late status updates.
    after = (
        datetime.fromisoformat(context.cursor) - timedelta(minutes=5)
        if context.cursor
        else before - timedelta(hours=1)
    )
    requests = []
    for run in adf.runs(after, before):
        if run.pipeline_name != adf.pipeline:
            continue
        if run.status in {"Failed", "Cancelled"}:
            context.log.warning(
                "ADF run %s ended %s. Check Monitor in ADF.", run.run_id, run.status
            )
        if run.status != "Succeeded":
            continue
        day = (run.parameters or {}).get("businessDate")
        if not isinstance(day, str) or not DAYS.has_partition_key(day):
            context.log.warning(
                "Skipping ADF run %s with invalid businessDate %r.", run.run_id, day
            )
            continue
        requests.append(
            dg.RunRequest(
                run_key=run.run_id,
                partition_key=day,
                tags={"adf_run_id": run.run_id},
                run_config=run_config(run.run_id),
            )
        )
    context.update_cursor(before.isoformat())
    if not requests:
        return dg.SkipReason(
            f"No eligible copies for {adf.pipeline} from {after.isoformat()} to {before.isoformat()}."
        )
    return requests
