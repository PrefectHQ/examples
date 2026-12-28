"""One input file per delivery. Only approved reports get a materialization."""

import csv
import hashlib
import io
import json
from collections import Counter
from pathlib import Path
from uuid import UUID

from dagster_azure.blob import AzureBlobStorageResource

import dagster as dg

DAYS = dg.DailyPartitionsDefinition(start_date="2026-01-01")
landed_file = dg.AssetSpec(
    "landed_file",
    description="The revenue CSV copied to Blob Storage by Azure Data Factory.",
    partitions_def=DAYS,
)
EXPECTED = ["App Store", "Google Play", "Vipps MobilePay", "Clearhaus"]
FIXTURES = {"complete", "missing-provider", "restored"}


class Delivery(dg.Config):
    delivery_id: str | None = None


def read_delivery(
    delivery_id: str, storage: AzureBlobStorageResource
) -> tuple[str, str]:
    """Named examples are local. ADF supplies a unique pipeline run ID."""
    if delivery_id in FIXTURES:
        path = Path("fixtures") / f"{delivery_id}.csv"
        return str(path), path.read_text(encoding="utf-8-sig")

    if str(UUID(delivery_id)) != delivery_id.lower():
        raise ValueError("Expected an ADF pipeline run ID")
    if not storage.account_url:
        raise ValueError("Set AZURE_STORAGE_ACCOUNT_URL to read ADF deliveries.")
    path = f"runs/{delivery_id}/revenue.csv"
    with storage.get_client() as client:
        raw = client.get_blob_client("landing", path).download_blob().readall()
    return f"landing/{path}", raw.decode("utf-8-sig")


def parse_rows(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != ["provider", "cents"]:
        raise ValueError("Expected a CSV with provider,cents")
    rows = []
    for row in reader:
        if None in row or not row["provider"] or not row["cents"]:
            raise ValueError("Each row needs one provider and one amount in cents")
        rows.append({"provider": row["provider"], "cents": int(row["cents"])})
    return rows


def last_ingestion(instance: dg.DagsterInstance, day: str, run: dg.DagsterRun):
    """Freeze a manual selection at the start of the original run, even on retry."""
    original = instance.get_run_record_by_id(run.root_run_id or run.run_id)
    if not original or original.start_time is None:
        raise dg.Failure("Cannot determine the original run's start time.")
    records = instance.fetch_materializations(
        dg.AssetRecordsFilter(
            asset_key=dg.AssetKey("daily_revenue"),
            asset_partitions=[day],
            before_timestamp=original.start_time,
        ),
        limit=1,
    ).records
    if not records:
        raise dg.Failure(f"Run report_job with a delivery_id for {day} first.")
    return records[0]


class DeliveryRows(dg.ConfigurableIOManager):
    """Keep each producing run's rows, including corrections for the same day."""

    blobs: AzureBlobStorageResource

    def handle_output(self, context: dg.OutputContext, obj: list[dict]):
        key = f"{context.partition_key}/{context.run_id}.json"
        data = json.dumps(obj).encode()
        if self.blobs.account_url:
            with self.blobs.get_client() as client:
                client.get_blob_client("report-rows", key).upload_blob(data)
        else:
            path = Path(
                context.step_context.instance.storage_directory(), "report-rows", key
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def load_input(self, context: dg.InputContext) -> list[dict]:
        day = context.partition_key
        run = context.step_context.dagster_run
        selected = context.step_context.job_def.asset_layer.executable_asset_keys
        if context.asset_key not in selected:
            # A standalone check or report has no producing step in its run.
            run_id = last_ingestion(context.instance, day, run).run_id
        else:
            # On a retry Dagster supplies the run that actually produced the output.
            run_id = context.upstream_output.run_id
        context.log.info("Loading %s rows from Dagster run %s", day, run_id)
        key = f"{day}/{run_id}.json"
        if self.blobs.account_url:
            with self.blobs.get_client() as client:
                data = (
                    client.get_blob_client("report-rows", key).download_blob().readall()
                )
        else:
            data = Path(
                context.step_context.instance.storage_directory(), "report-rows", key
            ).read_bytes()
        return json.loads(data)


def dollars(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100}.{abs(cents) % 100:02d}"


@dg.asset(
    description="One day's payment summaries in cents, before validation.",
    io_manager_key="delivery_rows",
    deps=[landed_file],
    partitions_def=DAYS,
)
def daily_revenue(
    context: dg.AssetExecutionContext, config: Delivery, blobs: AzureBlobStorageResource
) -> list[dict]:
    delivery_id = config.delivery_id
    expected = None
    if delivery_id is None:
        previous = last_ingestion(context.instance, context.partition_key, context.run)
        metadata = previous.asset_materialization.metadata
        delivery_id = metadata["delivery_id"].value
        expected = metadata["file_hash"].value

    source, text = read_delivery(delivery_id, blobs)
    digest = hashlib.sha256(text.encode()).hexdigest()
    if expected and expected != digest:
        raise dg.Failure(
            "The file has changed. Run report_job with the new delivery ID."
        )
    rows = parse_rows(text)
    context.add_output_metadata(
        {
            "delivery_id": delivery_id,
            "source": source,
            "file_hash": digest,
            "rows": len(rows),
            "subtotal": dollars(sum(row["cents"] for row in rows)),
        }
    )
    return rows


def provider_counts(rows):
    return Counter(row["provider"] for row in rows)


@dg.asset_check(asset=daily_revenue, blocking=True)
def all_providers_reported(daily_revenue):
    received = provider_counts(daily_revenue)
    expected = Counter(EXPECTED)
    missing = ", ".join((expected - received).elements())
    extra = ", ".join((received - expected).elements())
    return dg.AssetCheckResult(
        passed=received == expected,
        metadata={
            "missing": missing or "None",
            "extra or repeated": extra or "None",
            "rows": len(daily_revenue),
            "subtotal": dollars(sum(row["cents"] for row in daily_revenue)),
        },
    )


@dg.asset(description="Approved total for this delivery.", partitions_def=DAYS)
def published_report(
    context: dg.AssetExecutionContext, daily_revenue: list[dict]
) -> str:
    # A standalone run can select the report without the upstream check.
    if provider_counts(daily_revenue) != Counter(EXPECTED):
        raise dg.Failure("Every payment provider must report exactly once.")
    amount = dollars(sum(row["cents"] for row in daily_revenue))
    context.add_output_metadata({"revenue": amount, "providers": len(daily_revenue)})
    return amount
