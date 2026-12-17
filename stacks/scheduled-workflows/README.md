# Schedule a daily orders report in Dagster and Prefect

Tested with Python 3.12.16, Dagster 1.13.33 and Prefect 3.9.8. Use [uv](https://docs.astral.sh/uv/) and Python 3.12 or 3.13. Run commands from `stacks/scheduled-workflows`.

The February 3 file is missing at 06:00 UTC on February 4. Should the report fail, skip that day or wait for delivery? Try each policy against the same files with [Dagster](src/scheduled_workflows/dagster_app/) and [Prefect](src/scheduled_workflows/prefect_app/). Each line represents one order.

## Run the comparison

```sh
uv run --locked python main.py
```

[The walkthrough](main.py) uses a temporary inbox and local Prefect API. It evaluates Dagster ticks, registers Prefect deployments and calls the report code directly so you can see the results without waiting for a scheduler. It checks that repeated polls return the same Prefect run ID and that the Dagster sensor uses the date as its run key. The correction changes February 3 from two orders to three. The final backfill should show one order on February 2 and three on February 3.

| Policy | Dagster | Prefect |
| --- | --- | --- |
| Require yesterday’s file | `report_schedule` targets the last complete daily partition at 06:00 UTC. | The `daily` deployment runs at 06:00 UTC. The flow derives the previous date from its scheduled start. |
| Skip missing input | `if_ready` returns a skip reason before creating a run. | The `if-ready` deployment starts a run. The flow logs the missing date and completes without counting. |
| Process late files | `on_delivery` requests one run per date using a sensor run key. | `watch-orders/poll` checks every 30 seconds and submits `daily-orders/report` with an idempotency key per date. |
| Repair a range | Select partitions for a backfill. | The `backfill` flow calls the report with each date in an inclusive range. |

The first policy fails if the file is missing. The second leaves a gap until you repair it. Only the third keeps checking older dates.

## Where to find the code

Both implementations share [orders.py](src/scheduled_workflows/orders.py), which reads files from `inbox/` in the working directory. Run each terminal from the project root so both processes see the same files.

```text
src/scheduled_workflows/
├── orders.py
├── dagster_app/
│   ├── definitions.py
│   └── defs/
│       ├── assets.py
│       ├── jobs.py
│       ├── schedules.py
│       └── sensors.py
└── prefect_app/
    ├── flows.py
    ├── deployments.py
    └── backfill.py
```

Dagster loads the [definitions](src/scheduled_workflows/dagster_app/definitions.py) from `defs/`. To change the clock time, edit [schedules.py](src/scheduled_workflows/dagster_app/defs/schedules.py). To change how deliveries trigger runs, edit [sensors.py](src/scheduled_workflows/dagster_app/defs/sensors.py).

Prefect keeps the report and polling [flows](src/scheduled_workflows/prefect_app/flows.py) separate from their [deployment schedules](src/scheduled_workflows/prefect_app/deployments.py). The [backfill flow](src/scheduled_workflows/prefect_app/backfill.py) calls the same report for every date in the range.

## Watch a delivery

Start either or both systems on the same machine. Keep each long-running command in its own terminal. Use one trigger policy per system to avoid overlapping runs.

### Dagster

```sh
uv run --locked dg check defs
uv run --locked dg dev
```

Open the printed URL. Under **Automation**, enable only `on_delivery`. To try a time-based policy later, turn the sensor off and enable `report_schedule` or `if_ready`. Preview a tick to check the date.

### Prefect

Start a local server with a separate home for this demo.

```sh
export PREFECT_HOME="$PWD/.prefect"
uv run --locked prefect server start --port 4282
```

In another terminal, point the runner at that server and serve the polling and report deployments.

```sh
export PREFECT_API_URL=http://127.0.0.1:4282/api
uv run --locked serve-orders delivery
```

Open [Deployments](http://127.0.0.1:4282/deployments). To try a clock schedule, stop the runner with Ctrl+C and replace `delivery` with `daily` or `if-ready`. Check the active schedules before switching modes.

### Deliver two orders, then correct the file

```sh
mkdir -p inbox
printf 'A101\nA102\n' > inbox/orders-2026-02-03.txt
```

Wait for the next evaluation and report run. Check the `orders` metadata on the Dagster materialization and the count in the Prefect report logs. Both should show **2**. Subsequent polls should create no further report runs for this date, though the Prefect polling flow keeps running.

Append `A103` on its own line. The delivery keys still identify the original run. To get **3**, materialize the February 3 partition again in Dagster. In Prefect, run `daily-orders/report` manually with `report_date` set to `2026-02-03`.

### Backfill two days

Turn off the sensor and stop the Prefect runner. Keep the webservers running. Create the earlier file and run the Prefect backfill in a shell connected to the local API.

```sh
printf 'A100\n' > inbox/orders-2026-02-02.txt
export PREFECT_API_URL=http://127.0.0.1:4282/api
uv run --locked backfill-orders 2026-02-02 2026-02-03
```

In Dagster, open `daily_orders`, select February 2 and 3, 2026 and launch a backfill. Compare the partition counts with the Prefect output. Stop both servers with Ctrl+C when finished.

## What changes in production?

The shared reader scans the whole inbox for completed UTC dates from January 1, 2026 onward. Publish files atomically so a poll cannot see a partial delivery. With distributed workers, put the files in shared storage. For a large archive, track new arrivals with a cursor or delivery events. A date key suppresses repeat submissions even after a failed run, so plan retries or a manual repair. The two systems maintain independent run histories.

See [Dagster partitioned schedules](https://dagster.io/docs/guides/automate/schedules/constructing-schedules-for-partitioned-assets-and-jobs), [Dagster sensors](https://dagster.io/docs/guides/automate/sensors) and [serving Prefect deployments](https://docs.prefect.io/v3/how-to-guides/deployment_infra/run-flows-in-local-processes).
