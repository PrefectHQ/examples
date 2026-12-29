# Is the last kayak still in stock?

Dagster 1.13.34 · Python 3.12 · SQLite with FTS5 · [uv](https://docs.astral.sh/uv/)

The website, mobile app and shopping assistant agree there's one kayak left in aisle 12. Would you drive 40 minutes to pick it up?

The last kayak sold at 09:07. All three answers trace back to a single inventory file the store sent at 09:00. Rebuilding the table and search index at 10:29 keeps that old count.

## Run the walkthrough

From the repository root, run

```sh
cd dagster/projects/kayak-inventory
uv run --locked --python 3.12 python main.py
```

The example runs three Dagster materializations in a temporary directory. It uses a simulated clock, a CSV export and a SQLite full-text search index. A small Python function stands in for the assistant so you can inspect exactly what it would tell the shopper. You don't need an API key, a model or a running Dagster deployment.

```text
09:00  Store sends its count. 1 left in aisle 12.
09:07  Last kayak sold. The inventory feed goes offline.
09:15  No new file. Call the store before driving over.
10:29  Table and index rebuilt from the 09:00 count.
       Dagster stock check  FAIL (count is 89 minutes old)
10:30  Unchecked answer     1 left in aisle 12.
       Checked answer       Call the store before driving over.
10:31  Delivery resumes. Out of stock.
```

**The failed check is intentional.** The command exits successfully when the check passes, fails during the outage and passes after recovery.

## Trace the answer back to the store

```text
store_export  ──▶  inventory_table  ──▶  product_search_index
CSV from store     website and app      shopping assistant
```

- **Delivery.** The [source asset](src/kayak_inventory/definitions.py) has a 15-minute Dagster freshness policy. Only a new delivery materializes this asset. During the outage, the [walkthrough](main.py) selects just the downstream assets and their check.
- **Rebuild.** The table records both `counted_at` and `built_at`. The index carries those timestamps forward. At 10:29, the table is brand new and the count is 89 minutes old.
- **Lookup.** The app checks the age of the retrieved count each time someone asks. A missing, invalid, future or expired timestamp sends the shopper to the store for confirmation. Even a previously passing result can expire between runs.

Dagster's freshness policy monitors elapsed time since the source asset last materialized. The walkthrough runs in seconds, so it uses a separate Dagster asset check on the indexed count to exercise the same 15-minute window on the simulated clock. The app makes its own decision about what to display.

A freshness window still leaves room for a recent sale. At 09:08 the count is only eight minutes old, and the app would still say one kayak is available. A reservation or a live stock lookup is needed to guarantee pickup.

## Inspect the assets and run the tests

```sh
uv run --locked dg list defs
uv run --locked dg check defs
uv run --locked python -m unittest discover -v
```

The [tests](tests/test_inventory.py) cover the 15-minute cutoff, a missed export, the downstream rebuild, a cached answer after recovery and timestamps with different UTC offsets.
