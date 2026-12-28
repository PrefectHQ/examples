import os

from dagster_azure.blob import (
    AzureBlobStorageDefaultCredential,
    AzureBlobStorageResource,
)

import dagster as dg
from revenue.adf_delivery import DataFactory, report_job, watch_adf
from revenue.report import (
    DeliveryRows,
    all_providers_reported,
    daily_revenue,
    landed_file,
    published_report,
)


@dg.definitions
def defs():
    # Local fixtures need no Azure account. Only the sensor needs ADF settings.
    blobs = AzureBlobStorageResource(
        account_url=os.getenv("AZURE_STORAGE_ACCOUNT_URL", ""),
        credential=AzureBlobStorageDefaultCredential(),
    )
    return build_definitions(blobs)


def build_definitions(blobs: AzureBlobStorageResource):
    return dg.Definitions(
        assets=[landed_file, daily_revenue, published_report],
        asset_checks=[all_providers_reported],
        jobs=[report_job],
        sensors=[watch_adf],
        resources={
            "adf": DataFactory(
                subscription_id=dg.EnvVar("AZURE_SUBSCRIPTION_ID"),
                resource_group=dg.EnvVar("ADF_RESOURCE_GROUP"),
                factory=dg.EnvVar("ADF_FACTORY"),
                pipeline=dg.EnvVar("ADF_PIPELINE"),
            ),
            "blobs": blobs,
            "delivery_rows": DeliveryRows(blobs=blobs),
        },
    )
