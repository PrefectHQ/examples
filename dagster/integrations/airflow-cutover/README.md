# Check an Airflow to Dagster cutover

Python 3.11–3.14, Dagster 1.13.34 and [uv](https://docs.astral.sh/uv/).
Run this locally with timestamps from Airflow. You don't need a running scheduler,
a Dagster deployment or credentials.

Suppose Airflow processed Sunday's orders and Dagster will take over on Monday.
In New York, Sunday, March 8, 2026 lasted **23 hours**. If you give Airflow a
fixed 24-hour window starting at midnight, both systems cover the first hour
of Monday's orders.

## Try the overlap

From the repository root, run these commands. The first run installs the locked
dependencies. This example intentionally exits with code 1.

```sh
cd dagster/integrations/airflow-cutover
uv run --locked python cutover.py \
  --airflow-start 2026-03-08T05:00:00Z \
  --airflow-end 2026-03-09T05:00:00Z \
  --dagster-key 2026-03-09 --dagster-zone America/New_York
```

```text
Airflow in America/New_York: 2026-03-08T00:00:00-05:00 to 2026-03-09T01:00:00-04:00 (1 day, 0:00:00 elapsed, UTC offset changed)
Dagster in America/New_York: 2026-03-09T00:00:00-04:00 to 2026-03-10T00:00:00-04:00 (1 day, 0:00:00 elapsed)
Overlap of 1:00:00 from 2026-03-09T04:00:00+00:00 to 2026-03-09T05:00:00+00:00
```

The checker shows both windows in the Dagster time zone. Airflow ends at
1 a.m. and Dagster starts at midnight. The last line gives the overlap in UTC.

## Try a continuous handoff

If the final Airflow interval ends at Monday's local midnight, the windows
meet at 04:00 UTC. The UTC offset changes during Sunday's interval.

```sh
uv run --locked python cutover.py \
  --airflow-start 2026-03-08T00:00:00-05:00 \
  --airflow-end 2026-03-09T00:00:00-04:00 \
  --dagster-key 2026-03-09 --dagster-zone America/New_York
```

The checker reports `Continuous coverage at 2026-03-09T04:00:00+00:00` and exits 0.

## Try the gap

When clocks move back, November 1 lasts **25 hours** in New York. A fixed
24-hour window misses the hour from 04:00 to 05:00 UTC on November 2.

```sh
uv run --locked python cutover.py \
  --airflow-start 2026-11-01T04:00:00Z \
  --airflow-end 2026-11-02T04:00:00Z \
  --dagster-key 2026-11-02 --dagster-zone America/New_York
```

## Check your own plan

1. Copy [`data_interval_start` and `data_interval_end`](https://airflow.apache.org/docs/apache-airflow/2.11.0/templates-ref.html)
   from the last Airflow run whose output you intend to keep. Use ISO timestamps
   with `Z` or a numeric offset. The time the task finished can be hours later
   than the end of the data it processed.
2. Supply the first Dagster partition key and the partition definition's time
   zone. The command uses [`DailyPartitionsDefinition`](https://dagster.io/docs/api/dagster/partitions)
   with local midnight boundaries. For other schedules, pass your actual
   `partitions_def.time_window_for_partition_key(key)` as the second argument
   to `compare` in [cutover.py](cutover.py).
3. Check the reported interval against the orders you expect each system to own.
   Each window includes its start and excludes its end. A gap needs coverage.
   For an overlap, decide which system should process that slice before switching.

| Exit code | Meaning |
| --- | --- |
| 0 | The final Airflow interval ends exactly where Dagster starts. |
| 1 | The two windows leave a gap or cover some of the same time. |
| 2 | Invalid input, such as a timestamp without an offset or a Dagster window entirely before Airflow's. |

This checks the two planned time windows. It cannot tell whether a job ran,
whether its query used those boundaries or whether individual orders were duplicated.

Run `uv run --locked python test_cutover.py` to exercise the examples and edge cases.
