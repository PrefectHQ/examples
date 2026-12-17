# Two database demos with FastMCP

Tested locally with Python 3.12.16, FastMCP 4.2.10, SQLite 3.53.1 and DuckDB 2.0.1.

Run both demos with `uv run --locked python run_both.py` from this folder.
Each demo uses a separate temporary database. MotherDuck is optional.

## 1. Reconcile revenue in SQLite

How much did customers in the Americas pay in March? Read one resource for
the regional totals. Then use a tool to check the total against individual orders.

### Run the SQLite demo

From this directory with [uv](https://docs.astral.sh/uv/) installed, run

```sh
uv run --locked python main.py
```

The script creates a temporary SQLite file with 50,000 synthetic orders.
A FastMCP client calls the server in memory. The file disappears on exit.
You need no credentials or running database.

- [main.py](main.py) measures compact UTF-8 JSON for the full table
  (4,265,289 bytes) and the 36 monthly totals by region (2,665 bytes).
  This local comparison stays outside MCP.
- [server.py](server.py) serves `db://revenue/2026-03`. The JSON body is
  219 bytes in this run. The Americas (`amer`) account for 703 paid orders
  totaling 17,339,653 cents.
- The client calls `paid_orders` with the same month and region. It passes
  `next_after_id` back as `after_id` until the cursor is null. The script
  checks that the count and sum across 36 pages match the resource.

Try changing both March references in `demo()` to `2026-04` and rerun.
The totals change while the page size stays at 20.

### Check the boundaries

```sh
uv run --locked python -m unittest
```

The tests intentionally trigger validation errors for an invalid month and
region. They also check a month with no data, cursor boundaries and a failed
write through the server connection.

Only the seed step opens the file for writing. The handlers use fixed SQL
and bound parameters. Anyone who can call the tool can read every region
one page at a time. Use synthetic data here. A shared deployment needs
authentication and authorization for both reads.

## 2. Investigate checkout failures in DuckDB

```sh
uv run --locked python analytics_demo.py
```

[events.sql](events.sql) generates one million checkouts across 25 days.
[analytics_demo.py](analytics_demo.py) reopens the file read-only and reads
`analytics://daily/failed`. The client picks the day with the most failures
and calls `by_device` for that day and March 13.

| Day | Desktop | Mobile | Total failures |
| --- | ---: | ---: | ---: |
| March 13 | 400 | 400 | 800 |
| March 14 | 400 | 2,000 | 2,400 |

The tool accepts a date and an outcome of `paid` or `failed`. Both handlers
use fixed queries with bound values. Only the grouped counts cross MCP.
Try reading `analytics://daily/paid` to check the other side of the spike.

### Run the checkout demo on MotherDuck

1. In the MotherDuck SQL editor, create a fresh database with
   `CREATE DATABASE fastmcp_checkout;` and select it with `USE fastmcp_checkout;`.
   Run [events.sql](events.sql) there once with a setup account.
2. Set `motherduck_token` in your shell through your secret manager. Use a
   token with read-only access to the demo database. Keep it out of source
   files and connection strings.
3. Run `uv run --locked python analytics_demo.py --motherduck`.

The hosted path connects to `md:fastmcp_checkout` and reads the existing
table. It skips local seeding. The same counts should appear. This path
requires network access and may incur cloud charges. We tested the queries
locally and haven't verified a hosted run.
