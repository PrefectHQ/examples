# Test an Airflow 2 migration to Dagster

Airflow 2.11.0 · Dagster 1.13.33 · DuckDB 2.0.1 · Python 3.12

Both pipelines loaded 250 orders. Did the shop keep the $399 from a returned tent?

Run the four DAGs from [What changed when I migrated from Airflow 2 to Dagster?](https://dagster.io/blog/testing-airflow-2-to-dagster-migration), convert them to Dagster, and compare the results. Then change one payment status in a query to see what a row count misses.

## Run the migration

Use macOS or Linux with Git, [uv](https://docs.astral.sh/uv/) and a running Docker engine with Compose v2 or later. The first run downloads dependencies and an Airflow image. Each run fetches the pinned conversion scripts from GitHub. The shop data is synthetic and runs locally.

```sh
git clone https://github.com/PrefectHQ/examples.git
cd examples/dagster/projects/airflow-shop-migration
uv run --locked python main.py
```

The script runs Airflow in a one-off container and Dagster on your machine. It prints a new working directory under `.shop/` each time. When the wait step starts, the landing folder is empty. The example delivers the file 16 seconds later. The step checks every 10 seconds, so allow about 20 seconds for the first load.

Look for this result twice, once after the first load and again after loading the same file.

```text
Airflow: 250 rows, 250 distinct order IDs
Dagster: 250 rows, 250 distinct order IDs
All nine columns match for all 250 orders on 2026-11-24.
```

The last two jobs calculate revenue and write the report. The script checks that both reports agree on daily revenue and the top five customers. For November 24 the sample has 224 paid orders worth $42,939.

## Catch the $399 difference

Copy the command printed at the end of the run. For example, if the working directory was `.shop/run-abc123`, run this from the project folder.

```sh
uv run --locked python compare.py .shop/run-abc123 --simulate-refund
```

Both counts still read 250. The comparison exits with status 1 and prints two differences for order `20261124-00033`.

| Difference in Dagster | Item | Price | Status |
| --- | --- | ---: | --- |
| Missing row | Ultralight tent | $399 | refunded |
| Extra row | Ultralight tent | $399 | paid |

[compare.py](compare.py) opens both databases read-only. It changes the status only in the query and runs `EXCEPT ALL` in both directions so duplicates count. Run the same command without `--simulate-refund` to confirm the saved orders still match. You can run the comparison tests separately with `uv run --locked python -m unittest test_compare`.

## Inspect the conversion

[baseline.py](baseline.py) runs `extract_orders`, `ingest_orders`, `transform_orders` and `revenue_report` for the same logical date. [main.py](main.py) calls two scripts from [Dagster’s Airflow migration skill](https://github.com/dagster-io/skills/tree/d42e0aedd1e6fea0b008436a2cbcf097296e52db/plugins/dagster/skills/migrating-airflow-to-dagster). This example pins a newer revision than the article and uses task granularity so you can inspect the wait step.

1. `airflow_ir.py` loads the [sample DAGs](dags/) with Airflow and records the 12 tasks in `airflow/ir.json`. Loading DAGs executes Python code. Use only trusted inputs.
2. `convert_ir.py` writes the Dagster code to `shop/defs/` and a per-DAG report to `conversion.json` inside the run directory. Compare [the original FileSensor](dags/ingest_orders.py) with `shop/defs/ingest_orders.py`. Airflow can release a worker slot between checks in reschedule mode. The converted step polls within the running job.
3. [replay.py](replay.py) runs the generated jobs in process and verifies that the input CSVs match before comparing `airflow/warehouse.duckdb` and `dagster/warehouse.duckdb`.

This tests one day of data and the repeated load. The jobs run in a fixed order, so scheduler timing, dataset triggers and worker capacity need separate testing. For a failed run, check `airflow.log` and `conversion.log` in its working directory.
