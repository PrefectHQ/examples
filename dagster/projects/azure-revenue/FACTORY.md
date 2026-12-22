# Copy one revenue CSV per Azure Data Factory run

Reuse a test pipeline that accepts `fileName` and writes to `landing/runs/<ADF pipeline run ID>/revenue.csv`, or create a separate `copy_revenue` pipeline. The run ID lets Dagster read the exact file each run produced.

## Prepare the test storage

Upload `complete.csv`, `missing-provider.csv` and `restored.csv` to the root of the `incoming` blob container. Leave `absent.csv` out for the failure test. Use a separate `landing` container for output.

Use an Azure Blob Storage linked service with the [factory's managed identity](https://learn.microsoft.com/en-us/azure/data-factory/connector-azure-blob-storage#system-assigned-managed-identity-authentication). Keep credentials out of the pipeline and code.

- **ADF** needs **Storage Blob Data Reader** on `incoming` and **Storage Blob Data Contributor** on `landing`.
- **Dagster** needs permission to [query pipeline runs](https://learn.microsoft.com/en-us/azure/role-based-access-control/permissions/analytics#microsoftdatafactory) and **Storage Blob Data Reader** on `landing`.

## Configure the copy in ADF Studio

1. Under **Author**, select the pipeline canvas. In **Parameters**, add `fileName` of type **String**.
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

Use **Add trigger → Trigger now** with `fileName` set to `complete.csv`. In [Monitor → Pipeline runs](https://learn.microsoft.com/en-us/azure/data-factory/monitor-visually), copy the **Run ID** from the pipeline row. The Copy activity has a separate ID.

After **Succeeded**, open the [Copy output](https://learn.microsoft.com/en-us/azure/data-factory/copy-activity-monitoring) and check that `filesRead` and `filesWritten` both equal 1. In `landing`, open `runs/<that Run ID>/revenue.csv` and compare it with `complete.csv`.

Repeat with `missing-provider.csv`. ADF should succeed because the file exists. Dagster checks the provider data. With `absent.csv`, the [single-file copy should fail](https://learn.microsoft.com/en-us/azure/data-factory/copy-activity-fault-tolerance). Check the activity error for the missing source and confirm there is no output for that run ID.
