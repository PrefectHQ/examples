# Run the revenue project on Azure

Once the project works locally with [Azure Data Factory (ADF)](FACTORY.md), move it to [Dagster+ Hybrid](https://dagster.io/docs/deployment/dagster-plus/hybrid/architecture). Dagster hosts the UI and orchestration services. The **Azure Container Apps agent is in beta**. It runs continuously in Azure, starts a separate app for `revenue` and launches a Container Apps Job per Dagster run.

## 1. Deploy the agent

Use a Dagster+ Hybrid test deployment, Organization Admin access and an [agent token](https://dagster.io/docs/deployment/dagster-plus/management/tokens/agent-tokens). Run `az login`. Use a dedicated resource group with an Azure Container Registry (ACR) in [RBAC Registry Permissions mode](https://learn.microsoft.com/en-us/azure/container-registry/container-registry-rbac-built-in-roles-overview). You’ll need permission to create resources and assign roles.

The template shares one managed identity across the agent, code server and run Jobs. It grants **Contributor** on the whole group by default. Have an administrator create [Dagster’s narrower agent role](https://dagster.io/docs/deployment/dagster-plus/hybrid/azure/container-apps-agent#limiting-the-agents-azure-permissions) first. Run [Step 1 of the deployment guide](https://dagster.io/docs/deployment/dagster-plus/hybrid/azure/container-apps-agent#step-1-deploy-the-agent) with `agentRoleDefinitionId` and `acrResourceId`. Confirm **Agents → Running** in Dagster+.

## 2. Give the project access

The template grants access to manage apps and Jobs and pull images from ACR. In Azure [Access control (IAM)](https://learn.microsoft.com/en-us/azure/role-based-access-control/role-assignments-portal), give the shared identity these project permissions.

- For the `watch_adf` sensor, assign a [custom role](https://learn.microsoft.com/en-us/azure/role-based-access-control/custom-roles-portal) at factory scope with both [run query permissions](https://learn.microsoft.com/en-us/azure/role-based-access-control/permissions/analytics#microsoftdatafactory), `Microsoft.DataFactory/factories/querypipelineruns/action` and `Microsoft.DataFactory/factories/querypipelineruns/read`.
- For `report_job`, [assign blob roles by container](https://learn.microsoft.com/en-us/azure/storage/blobs/assign-azure-role-data-access). Use **Storage Blob Data Reader** on `landing` and **Storage Blob Data Contributor** on `report-rows`. ADF uses its own identity to write to `landing`.

Re-executing a failed run starts a new Job. The [Container Apps agent](https://dagster.io/docs/deployment/dagster-plus/hybrid/azure/container-apps-agent#limitations) uses temporary local storage. Keep the parsed rows in `report-rows` for as long as you need to retry runs.

Allow outbound HTTPS to [Dagster+ endpoints](https://dagster.io/docs/deployment/dagster-plus/management/dagster-ips), Azure Resource Manager, ACR, Key Vault and Blob Storage. For [private storage](https://learn.microsoft.com/en-us/azure/storage/common/storage-private-endpoints), check DNS and routing from the new virtual network. Dagster+ needs no inbound access and receives run metadata and compute logs by default.

## 3. Build and register the code location

Replace the registry name and run this from the project root. The [ACR build](https://learn.microsoft.com/en-us/cli/azure/acr#az-acr-build) uses a temporary directory to exclude `.env`.

```bash
ACR="yourregistry"
uv add dagster-cloud
uv run dg check defs
stage=$(mktemp -d)
cp -R pyproject.toml uv.lock src "$stage/"
cat > "$stage/Dockerfile" <<'DOCKER'
FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim
WORKDIR /app
COPY . .
RUN uv sync --locked --no-dev
ENV PATH="/app/.venv/bin:$PATH"
DOCKER
az acr build --registry "$ACR" --image revenue:1 "$stage"
registry=$(az acr show --name "$ACR" --query loginServer -o tsv)
```

In the same shell, load a [Dagster+ user token](https://dagster.io/docs/deployment/dagster-plus/management/tokens/user-tokens) into `DAGSTER_CLOUD_API_TOKEN` from your secret manager. Replace the organization and deployment names. This command updates only `revenue`.

```bash
uv run dagster-cloud workspace add-location revenue \
  --organization "your-organization" --deployment "your-test-deployment" \
  --image "$registry/revenue:1" --module-name revenue.definitions
```

In [Deployment → Environment variables](https://dagster.io/docs/deployment/dagster-plus/management/environment-variables/dagster-ui), scope these settings to the test deployment and `revenue`. Reload the location after saving.

- Set `AZURE_SUBSCRIPTION_ID`, `ADF_RESOURCE_GROUP`, `ADF_FACTORY`, `ADF_PIPELINE` (`copy_revenue`) and `AZURE_STORAGE_ACCOUNT_URL` (`https://<account>.blob.core.windows.net`).
- Set `AZURE_CLIENT_ID` to the shared identity’s **client ID** so [DefaultAzureCredential](https://learn.microsoft.com/en-us/python/api/azure-identity/azure.identity.defaultazurecredential) selects it.

## 4. Verify one copy

1. Stop the local sensor and enable `watch_adf` in Dagster+. The first tick scans the past hour and may launch jobs for earlier copies.
2. Trigger `copy_revenue` with `fileName=complete.csv` and `businessDate=2026-12-14`. In ADF **Monitor → Pipeline runs**, match the pipeline run ID to `landing/runs/<ADF run ID>/revenue.csv` and the `adf_run_id` tag on `report_job` in Dagster+.
3. Use the **Dagster** run ID to locate `report-rows/2026-12-14/<Dagster run ID>.json`. Confirm that `all_providers_reported` passed. The `published_report` materialization for `2026-12-14` should show four providers and **$200.00**.

**Already running Azure Kubernetes Service?** Install the [Kubernetes agent with Helm](https://dagster.io/docs/deployment/dagster-plus/hybrid/azure/aks-agent), [connect the cluster to ACR](https://dagster.io/docs/deployment/dagster-plus/hybrid/azure/acr-user-code#step-2-set-up-an-azure-container-registry) and configure [Microsoft Entra Workload ID](https://azure.github.io/azure-workload-identity/docs/quick-start.html). Grant ADF access to the code server’s workload identity and Blob access to the run pod’s identity.

**Verification scope.** The registration command was checked locally with a mocked client. The image build, Azure resources, permissions, connectivity and live ADF-to-Dagster run remain untested.
