# Check daily revenue with Dagster and Azure Data Factory

Dagster 1.13.34 · dagster-azure 0.29.34 · Python 3.12 · [uv](https://docs.astral.sh/uv/getting-started/installation/)

Both [the complete file](fixtures/complete.csv) and [the incomplete one](fixtures/missing-provider.csv) add up to $200. One says Google Play made us zero dollars. The other says nothing about Google Play. Which report would you send to accounting?

This example checks that each payment provider sent exactly one daily total. The sample amounts are fictional and in US cents.

## Try it without Azure

From the root of the examples repository, run these commands in a shell with `AZURE_STORAGE_ACCOUNT_URL` unset. You can use the local CSVs without an Azure account or credentials.

```bash
cd dagster/projects/azure-revenue
uv sync --locked --python 3.12
uv run dg check defs
uv run python demo.py
```

```text
complete           $200.00    missing: None            report: published
missing-provider   $200.00    missing: Google Play     report: blocked
restored           $200.00    missing: None            report: published
```

The script publishes Monday’s report for `2026-01-05`. Tuesday’s first delivery fails the check. The corrected file fills the same `2026-01-06` partition. A published report is a Dagster event with the approved total. Nothing is emailed or written to a financial system.

Open [the three files](fixtures/) side by side. The restored file is intentionally identical to the original. Try adding a second zero-dollar Clearhaus row to the incomplete file. Four rows and the same subtotal still fail the check. The test suite exercises this variation in memory.

## See the results in Dagster

To keep local history, set a new folder for this example in the same shell. On macOS or Linux, run the following commands.

```bash
export DAGSTER_HOME="$PWD/.dagster"
mkdir -p "$DAGSTER_HOME"
uv run python demo.py --persist
uv run dg dev
```

Open [the local UI](http://localhost:3000). Pick **Catalog → daily_revenue → Checks → all_providers_reported → Execution history**. On the failed row, open **Metadata**. The result lists Google Play as missing. On **Events**, select that same run to see the source file. **Lineage** connects the external `landed_file` to `daily_revenue` and then `published_report`. Leave `watch_adf` off unless you have configured a real test factory. Stop the local server with Ctrl+C.

To run Monday alone, use the delivery ID in [sample.yaml](sample.yaml).

```bash
uv run dg launch --job report_job --partition 2026-01-05 --config sample.yaml
```

## Retry a report or rerun a day

`daily_revenue` saves the parsed rows as JSON by business date and Dagster run ID. The local demo uses the instance’s storage directory. In Azure the rows live in `report-rows/<businessDate>/<Dagster run ID>.json`.

- **Retry from failure.** If the report step fails after ingestion, the retry reads the rows saved by the original run. The [retry test](tests/test_retry.py) gives the first delivery a $201 total, processes a second copy for $200 on the same day, then checks that the retry still publishes $201.
- **Run just the check or report.** Select a day to use its most recently ingested rows. The report checks the providers itself because a standalone run can skip the upstream check.
- **Rerun ingestion.** Without a delivery ID, `daily_revenue` reopens the last source file for the selected day and verifies its fingerprint. If the day has no history, supply a delivery ID.

## Connect an existing Azure Data Factory pipeline

1. Follow the [file copy instructions](FACTORY.md) to create the containers and test pipeline. ADF’s `businessDate` parameter selects the Dagster partition. Its pipeline run ID identifies the exact copy at `landing/runs/<pipeline run ID>/revenue.csv`.
2. Install the [Azure CLI](https://learn.microsoft.com/en-us/cli/azure/install-azure-cli). Sign in with `az login` using a test identity with ADF query permissions, read access to `landing` and read/write access to `report-rows`. Set these variables in the shell that starts Dagster. Use the factory's resource group even if storage lives elsewhere.

```bash
export DAGSTER_HOME="$PWD/.dagster/azure"
mkdir -p "$DAGSTER_HOME"
export AZURE_SUBSCRIPTION_ID="your-subscription-id"
export ADF_RESOURCE_GROUP="your-factory-resource-group"
export ADF_FACTORY="your-factory"
export ADF_PIPELINE="copy_revenue"
export AZURE_STORAGE_ACCOUNT_URL="https://youraccount.blob.core.windows.net"
uv run dg dev
```

3. Under **Automation**, enable `watch_adf`. Its first evaluation checks the preceding hour for the named pipeline, so use an isolated test pipeline. Subsequent evaluations use the previous query time with five minutes of overlap. Run this sensor in only one Dagster instance at a time.
4. Trigger the files in [FACTORY.md](FACTORY.md) individually. In **Monitor** in ADF, match the pipeline run ID to the `adf_run_id` tag in **Runs** and the `source` path under **daily_revenue → Events**. These are expected outcomes for live Azure.

| `fileName` | `businessDate` | ADF | Expected Dagster result |
| --- | --- | --- | --- |
| `complete.csv` | `2026-12-14` | Succeeded | Record $200 from four sources. |
| `missing-provider.csv` | `2026-12-15` | Succeeded | Mark the check failed and skip the report. |
| `absent.csv` | `2026-12-15` | Failed | Log the status in the sensor. Start no job for this ID. |
| `restored.csv` | `2026-12-15` | Succeeded | Check the new copy and record $200. |

When a query finds no eligible copies, the sensor shows the pipeline name and time window. Check `ADF_PIPELINE` and the `businessDate` parameter if you expected a delivery. A failed query is a sensor error. A successful query returning a failed copy is a normal sensor evaluation. A successful copy followed by a missing or unreadable blob fails the job. If no copy ever starts, the sensor has no event to observe. Set a separate arrival deadline or alert in production.

To backfill a missing day, find a successful copy for that date in ADF. Replace `complete` in [sample.yaml](sample.yaml) with its pipeline run ID. Run the [single-day launch command](#see-the-results-in-dagster) with `--partition` set to that copy’s `businessDate`. This creates a new Dagster run. Sensor run keys deduplicate requests from that sensor only. If the copy failed, fix the source and run the ADF pipeline again.

## Test the Azure handoff locally

`uv run python -m unittest discover -s tests -v` runs the local tests. To include the optional Blob Storage test, start [Azurite](https://learn.microsoft.com/en-us/azure/storage/common/storage-use-azurite), Microsoft's Azure Storage emulator. You’ll need Node.js 22 or newer, npm and OpenSSL. Use a fresh terminal in the project folder.

```bash
export DAGSTER_HOME="$PWD/.dagster/azurite"
mkdir -p "$DAGSTER_HOME"
export AZURITE_TEST_KEY="$(openssl rand -base64 32)"
AZURITE_ACCOUNTS="revenue:$AZURITE_TEST_KEY" npx --yes --package=azurite@3.38.0 azurite-blob \
  --blobHost 127.0.0.1 --blobPort 10792 --location "$(mktemp -d)" \
  --skipApiVersionCheck --silent &
emulator_pid=$!
```

Wait for the local Blob service to start. In that same shell, run the tests and the replay.

```bash
uv run python -m unittest discover -s tests -v
uv run python replay.py
uv run python replay.py --only missing-provider
kill "$emulator_pid"
unset AZURITE_TEST_KEY
uv run dg dev
```

The replay uploads the sample files to local storage, supplies simulated ADF HTTP responses to the Azure SDK, evaluates the real sensor, and executes each requested job in process. The last command in the replay leaves a failed check visible in **Checks → Overview**. The replay injects a local storage resource for those runs only. Use the fixture demo above for interactive reruns after stopping Azurite. The unfiltered logs show that expected failure. The replay supplies no live credentials and uses a local-only emulator key. It bypasses the Dagster daemon's scheduling and deduplication. The emulator skips API version rejection for this test, so this cannot establish live cloud compatibility.

## Read the code

- [The sensor](src/revenue/adf_delivery.py) queries all pages of pipeline runs. A successful copy needs a `businessDate` in `YYYY-MM-DD` format from `2026-01-01` through yesterday UTC. The sensor logs a warning and skips missing or invalid dates. It uses the date as the partition key and the ADF run ID as the [run key](https://dagster.io/docs/guides/automate/sensors), tag and asset configuration.
- [The report](src/revenue/report.py) reads the file via [dagster-azure](https://pypi.org/project/dagster-azure/), counts each provider, and records source, rows and subtotal. The [blocking check](https://dagster.io/docs/guides/test/asset-checks) prevents the downstream report from running on failure.
- [CI](verify.py) runs the demo and [tests](tests/), including provider checks, sensor pagination, daily partitions, retries and standalone runs. The optional storage test exercises the Blob path with Azurite.
- [Hosting](HOSTING.md) covers Dagster+ Hybrid on Azure Container Apps or Azure Kubernetes Service. [Other Azure integrations](OPTIONS.md) covers existing copy tools, Fabric and Azure DevOps.

The sample trusts the exporter's definition of one day and one currency. It cannot tell whether a provider reported the correct amount. For production, validate the business date, currency, provider roster and source totals. Write each result to a durable destination keyed by business date and delivery, and decide how readers see a late report. A previous successful total remains in history if a new run fails.
