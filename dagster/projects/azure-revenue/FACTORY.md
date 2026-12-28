# Copy one revenue CSV per Azure Data Factory run

Reuse a test pipeline that accepts `fileName` and `businessDate` and writes to `landing/runs/<ADF pipeline run ID>/revenue.csv`, or create a separate `copy_revenue` pipeline. The date tells Dagster which day to update. The run ID identifies the exact copy, even when two files arrive for the same day.

## Prepare the test storage

Create three blob containers in one test storage account. Upload `complete.csv`, `missing-provider.csv` and `restored.csv` to the root of `incoming`. Leave `absent.csv` out for the failure test. ADF copies each CSV into `landing`. Dagster saves the parsed rows in `report-rows` so a retry can read the original input.

Use an Azure Blob Storage linked service with the [factory's managed identity](https://learn.microsoft.com/en-us/azure/data-factory/connector-azure-blob-storage#managed-identity). Keep credentials out of the pipeline and code.

- **ADF** needs **Storage Blob Data Reader** on `incoming` and **Storage Blob Data Contributor** on `landing`.
- **Dagster** needs permission to [query pipeline runs](https://learn.microsoft.com/en-us/azure/role-based-access-control/permissions/analytics#microsoftdatafactory). [Assign blob roles by container](https://learn.microsoft.com/en-us/azure/storage/blobs/assign-azure-role-data-access) with **Storage Blob Data Reader** on `landing` and **Storage Blob Data Contributor** on `report-rows`.

## Configure the copy in ADF Studio

1. Under **Author**, select the pipeline canvas. In **Parameters**, add `fileName` and `businessDate`, both of type **String**. The sensor reads `businessDate` from the [pipeline run](https://learn.microsoft.com/en-us/rest/api/datafactory/pipeline-runs/query-by-factory?view=rest-datafactory-2018-06-01). Only `fileName` needs to reach the source dataset.
2. Create two Azure Blob Storage datasets using the linked service. Choose [Binary](https://learn.microsoft.com/en-us/azure/data-factory/format-binary) with no compression for both. ADF will copy the bytes without checking the CSV rows.
3. Add each dataset's string parameter under **Parameters**. Set the file path under **Connection**. Use **Add dynamic content** for [expressions](https://learn.microsoft.com/en-us/azure/data-factory/how-to-expression-language-functions) starting with `@`.

| Dataset | String parameter | Container | Directory | File name |
| --- | --- | --- | --- | --- |
| Source | `fileName` | `incoming` | Leave blank | `@dataset().fileName` |
| Sink | `runFolder` | `landing` | `@dataset().runFolder` | `revenue.csv` |

4. Add one **Copy data** activity. On **Source**, choose the source dataset and **File path in dataset**. Set its `fileName` value to `@pipeline().parameters.fileName`.
5. On **Sink**, choose the sink dataset. Set `runFolder` to `@concat('runs/', pipeline().RunId)` to include the [pipeline run ID](https://learn.microsoft.com/en-us/azure/data-factory/control-flow-system-variables).
6. Validate and publish the test changes. Use the published pipeline name in your local configuration.

## Verify the result

Use **Add trigger → Trigger now** with `fileName` set to `complete.csv` and `businessDate` set to `2026-12-14`. Use a date in `YYYY-MM-DD` format from `2026-01-01` through yesterday UTC. In [Monitor → Pipeline runs](https://learn.microsoft.com/en-us/azure/data-factory/monitor-visually), copy the **Run ID** from the pipeline row. The Copy activity has a separate ID.

After **Succeeded**, open the [Copy output](https://learn.microsoft.com/en-us/azure/data-factory/copy-activity-monitoring) and check that `filesRead` and `filesWritten` both equal 1. In `landing`, open `runs/<that Run ID>/revenue.csv` and compare it with `complete.csv`.

Set `businessDate` to `2026-12-15` for the next three triggers. Wait for each result before starting the next.

1. With `missing-provider.csv`, ADF should succeed. Dagster’s provider check should block the report.
2. With `absent.csv`, the [single-file copy should fail](https://learn.microsoft.com/en-us/azure/data-factory/copy-activity-fault-tolerance). Check the activity error for the missing source and confirm there is no output for that run ID.
3. With `restored.csv`, expect a new pipeline run ID. In Dagster, look for the $200 report on the same `2026-12-15` partition.
