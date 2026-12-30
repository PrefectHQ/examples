# Dagster examples

Examples for [Dagster](https://docs.dagster.io) and Dagster+.

Should you move to Dagster or upgrade to Airflow 3?
The [Dagster migration and Airflow 3 readiness checker](integrations/airflow-readiness/)
estimates the work to move each DAG to Dagster, flags upgrade risks and
suggests what to verify before switching.

Migrating from Airflow? Use the [Airflow cutover checker](integrations/airflow-cutover/)
to find gaps or overlaps between the last Airflow data interval and the first
Dagster partition, including on days when the clocks change.

| Folder | What goes here |
| --- | --- |
| `projects/<name>/` | Complete showcase projects, each a self-contained Dagster project |
| `integrations/<tool>/` | Dagster with one other tool |

Snippets that exist only to test a page in the Dagster docs (`docs_snippets`) stay in the Dagster repo next to that page.

Every example follows the [example contract](../internal/example-contract.md) and is listed in [`CATALOG.yaml`](../CATALOG.yaml).
