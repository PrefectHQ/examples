"""One input file per delivery. Only approved reports get a materialization."""

import csv
import hashlib
import io
import os
from collections import Counter
from pathlib import Path
from uuid import UUID

from dagster_azure.blob import (
    AzureBlobStorageDefaultCredential,
    AzureBlobStorageResource,
)

import dagster as dg

EXPECTED = ["App Store", "Google Play", "Vipps MobilePay", "Clearhaus"]
FIXTURES = {"complete", "missing-provider", "restored"}


class Delivery(dg.Config):
    delivery_id: str | None = None


def read_delivery(
    delivery_id: str, storage: AzureBlobStorageResource | None = None
) -> tuple[str, str]:
    """Named examples are local. ADF supplies a unique pipeline run ID."""
    if delivery_id in FIXTURES:
        path = Path("fixtures") / f"{delivery_id}.csv"
        return str(path), path.read_text(encoding="utf-8-sig")

    if str(UUID(delivery_id)) != delivery_id.lower():
        raise ValueError("Expected an ADF pipeline run ID")
    if storage is None:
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


class DeliveryRows(dg.IOManager):
    """Share rows within one run. For a separate UI run, verify the last input."""

    def __init__(self, storage: AzureBlobStorageResource | None = None):
        self.storage = storage
        self.rows = None

    def read(self, instance, delivery_id=None):
        expected = None
        if delivery_id is None:
            event = instance.get_latest_materialization_event(
                dg.AssetKey("daily_revenue")
            )
            metadata = event.asset_materialization.metadata if event else {}
            if "delivery_id" not in metadata or "file_hash" not in metadata:
                raise dg.Failure("Run report_job with a delivery_id first.")
            delivery_id = metadata["delivery_id"].value
            expected = metadata["file_hash"].value

        source, text = read_delivery(delivery_id, self.storage)
        digest = hashlib.sha256(text.encode()).hexdigest()
        if expected and expected != digest:
            raise dg.Failure(
                "The file has changed. Run report_job with the new delivery ID."
            )
        return parse_rows(text), {
            "delivery_id": delivery_id,
            "source": source,
            "file_hash": digest,
        }

    def handle_output(self, context, obj):
        self.rows = obj

    def load_input(self, context):
        if self.rows is None:
            self.rows, _ = self.read(context.instance)
        return self.rows


@dg.io_manager
def delivery_rows():
    url = os.environ.get("AZURE_STORAGE_ACCOUNT_URL")
    if not url:
        return DeliveryRows()
    return DeliveryRows(
        AzureBlobStorageResource(
            account_url=url, credential=AzureBlobStorageDefaultCredential()
        )
    )


def dollars(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100}.{abs(cents) % 100:02d}"


@dg.asset(
    description="One day's payment summaries in cents, before validation.",
    io_manager_key="delivery_rows",
    required_resource_keys={"delivery_rows"},
)
def daily_revenue(context: dg.AssetExecutionContext, config: Delivery) -> list[dict]:
    rows, metadata = context.resources.delivery_rows.read(
        context.instance, config.delivery_id
    )
    context.add_output_metadata(
        {
            **metadata,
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


@dg.asset(description="Approved total for this delivery.")
def published_report(
    context: dg.AssetExecutionContext, daily_revenue: list[dict]
) -> str:
    # A standalone run can select the report without the upstream check.
    if provider_counts(daily_revenue) != Counter(EXPECTED):
        raise dg.Failure("Every payment provider must report exactly once.")
    amount = dollars(sum(row["cents"] for row in daily_revenue))
    context.add_output_metadata({"revenue": amount, "providers": len(daily_revenue)})
    return amount
