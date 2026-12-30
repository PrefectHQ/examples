# Dagster examples

Examples for [Dagster](https://docs.dagster.io) and Dagster+.

Considering an Airflow upgrade? The [Airflow 3 readiness checker](integrations/airflow-readiness/)
flags upgrade risks and estimates the work to migrate each DAG to Dagster.

Migrating from Airflow? Use the [Airflow cutover checker](integrations/airflow-cutover/)
to find gaps or overlaps between the last Airflow data interval and the first
Dagster partition, including on days when the clocks change.

| Folder | What goes here |
| --- | --- |
| `projects/<name>/` | Complete showcase projects, each a self-contained Dagster project |
| `integrations/<tool>/` | Dagster with one other tool |

Snippets that exist only to test a page in the Dagster docs (`docs_snippets`) stay in the Dagster repo next to that page.

Every example follows the [example contract](../internal/example-contract.md) and is listed in [`CATALOG.yaml`](../CATALOG.yaml).
