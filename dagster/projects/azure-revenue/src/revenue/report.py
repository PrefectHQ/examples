"""One input file per delivery. Only approved reports get a materialization."""

import csv
import io
import os
from collections import Counter
from pathlib import Path
from uuid import UUID

from dagster_azure.blob import (
    AzureBlobStorageDefaultCredential,
    AzureBlobStorageKeyCredential,
    AzureBlobStorageResource,
)

import dagster as dg

EXPECTED = ["App Store", "Google Play", "Vipps MobilePay", "Clearhaus"]
FIXTURES = {"complete", "missing-provider", "restored"}


class Delivery(dg.Config):
    delivery_id: str


def read_delivery(delivery_id: str) -> tuple[str, str]:
    """Named examples are local. ADF supplies a unique pipeline run ID."""
    if delivery_id in FIXTURES:
        path = Path("fixtures") / f"{delivery_id}.csv"
        return str(path), path.read_text(encoding="utf-8-sig")

    if str(UUID(delivery_id)) != delivery_id.lower():
        raise ValueError("Expected an ADF pipeline run ID")
    path = f"runs/{delivery_id}/revenue.csv"
    if os.environ.get("AZURITE_TEST_KEY"):
        # Emulator only. Never send the development key to an external endpoint.
        storage = AzureBlobStorageResource(
            account_url="http://127.0.0.1:10792/revenue",
            credential=AzureBlobStorageKeyCredential(
                key=os.environ["AZURITE_TEST_KEY"]
            ),
        )
    else:
        storage = AzureBlobStorageResource(
            account_url=os.environ["AZURE_STORAGE_ACCOUNT_URL"],
            credential=AzureBlobStorageDefaultCredential(),
        )
    with storage.get_client() as client:
        raw = client.get_blob_client("landing", path).download_blob().readall()
    return f"landing/{path}", raw.decode("utf-8-sig")


def dollars(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100}.{abs(cents) % 100:02d}"


@dg.asset(description="One day's payment summaries in cents, before validation.")
def daily_revenue(context: dg.AssetExecutionContext, config: Delivery) -> list[dict]:
    source, text = read_delivery(config.delivery_id)
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != ["provider", "cents"]:
        raise ValueError("Expected a CSV with provider,cents")
    rows = []
    for row in reader:
        if None in row or not row["provider"] or not row["cents"]:
            raise ValueError("Each row needs one provider and one amount in cents")
        rows.append({"provider": row["provider"], "cents": int(row["cents"])})
    context.add_output_metadata(
        {
            "source": source,
            "rows": len(rows),
            "subtotal": dollars(sum(row["cents"] for row in rows)),
        }
    )
    return rows


@dg.asset_check(asset=daily_revenue, blocking=True)
def all_providers_reported(daily_revenue):
    received = Counter(row["provider"] for row in daily_revenue)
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


@dg.asset(description="Approved total for this delivery. Recorded only in Dagster.")
def published_report(
    context: dg.AssetExecutionContext, daily_revenue: list[dict]
) -> str:
    amount = dollars(sum(row["cents"] for row in daily_revenue))
    context.add_output_metadata({"revenue": amount, "providers": len(daily_revenue)})
    return amount
