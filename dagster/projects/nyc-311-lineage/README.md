# Asset lineage and downstream impact analysis with NYC 311 data

Targets Dagster 1.13.32, dagster-dbt 0.29.32, dbt-duckdb 1.11.1 and Python 3.12 to 3.14.

A small city-operations warehouse built from public data, with lineage you can query. It answers two questions:

- **What's upstream and downstream of this table?** Dagster reads the lineage from how the assets are defined: dbt `ref()` and `source()` calls, `deps` on Python assets, and YAML declarations for tools Dagster doesn't run.
- **A dataset broke. What does it affect?** First at the asset level with the asset selection syntax, then at the column level from the lineage dbt records at run time, then in time: which days are affected, and which deadlines will be missed.

```mermaid
flowchart LR
  subgraph sources [external sources]
    S1[nyc_open_data/311_service_requests]
    S2[nyc_open_data/population_by_borough]
    S3[open_meteo/weather_api]
  end
  S1 --> R1[raw/service_requests]
  S2 --> R2[raw/borough_population]
  S3 --> R3[raw/weather_daily]
  R1 --> ST1[stg_service_requests] --> INT[int_service_requests_enriched]
  R2 --> ST2[stg_borough_population]
  R3 --> ST3[stg_weather_daily]
  INT --> F1[fct_requests_daily]
  INT --> F2[fct_agency_response_times]
  INT --> M1[mart_complaints_vs_weather]
  ST3 --> M1
  F1 --> M2[mart_requests_per_capita]
  ST2 --> M2
  F2 --> SLA[agency_sla_breaches]
  SEED[agency_sla_targets seed] --> SLA
  F1 --> FC[analytics/borough_request_forecast]
  SLA --> EX[exports/agency_sla_report]
  subgraph consumers [external consumers]
    HEX[hex/city_ops_dashboard]
    GS[google_sheets/agency_sla_tracker]
  end
  M1 --> HEX
  M2 --> HEX
  FC --> HEX
  EX --> GS
```

The data is real and needs no account or API key:

| Source | What we load |
| --- | --- |
| [311 Service Requests from 2020 to Present](https://data.cityofnewyork.us/d/erm2-nwe9), NYC Open Data | One partition per day, about 10,000 requests a day |
| [NYC Population by Borough](https://data.cityofnewyork.us/d/xywu-7bv9), NYC Open Data | 2020 census counts |
| [Open-Meteo](https://open-meteo.com/) weather API, [CC BY 4.0](https://open-meteo.com/en/license) | Daily Central Park weather for the same days |

The SLA targets in [`agency_sla_targets.csv`](dbt_project/seeds/agency_sla_targets.csv) are illustrative, not official NYC targets.

## What's in the project

It's a [Dagster components](https://docs.dagster.io/guides/build/components) project. Everything under [`defs/`](src/nyc_311_lineage/defs) loads into one asset graph:

| Folder | What it defines | How |
| --- | --- | --- |
| `sources/` | The three public datasets, as external assets | `ExternalAssetsComponent`, a 10-line custom component |
| `ingest/service_requests/`, `ingest/borough_population/` | Raw tables in DuckDB, with row-level checks | `SocrataDatasetComponent`, a custom component used twice from YAML |
| `ingest/weather.py` | The raw weather table | A plain `@asset` |
| `transform/` | One asset per dbt model and seed, and one asset check per dbt test | `DbtSliceComponent`, a small subclass of `dagster_dbt.DbtProjectComponent`, with `include_metadata: [column_metadata, row_count]`. It's loaded twice: once for the daily models, once for the rolling ones |
| `automation.py` | The sensor that runs each asset when its automation condition is true | `AutomationConditionSensorDefinition`, on by default |
| `analytics/` | A per-borough forecast and a CSV export, both with column lineage | Plain `@asset`s that attach `dagster/column_lineage` |
| `consumers/` | The Hex dashboard and the Google Sheet that people read | `ExternalAssetsComponent` |

Every raw table, mart, export and dashboard has an owner (`team:data-platform`, `team:city-analytics` or `team:ops-reporting`), so an impact query also tells you who to tell. The staging and intermediate dbt models in between have none.

### Partitions, automation and deadlines

[`policies.py`](src/nyc_311_lineage/policies.py) says when data is due, in one place:

- **Daily partitions.** The 311 and weather tables, and the dbt models that keep one row per request or per day (tagged `daily`), are partitioned by New York calendar day. A run loads, checks and replaces only its days. The dbt models are incremental, and Dagster passes each run's window to dbt as `start_date` and `end_date` vars.
- **Rolling summaries.** Agency response times, SLA breaches, requests per capita, the forecast and the export aren't partitioned. They're rebuilt from the last 14 days whenever the days they read change.
- **Automation.** At 6am the raw tables load the latest complete day (`INGEST_DAILY_AT_6AM`). Everything downstream runs as soon as its inputs update and waits while one is missing or running (`AutomationCondition.eager()`). No schedule or job lists the steps.
- **Deadlines.** Freshness policies cascade: raw tables by 7am, marts by 8am, the forecast and the ops team's export by 9am. Reference data that changes once a decade has none.

## Run it

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
export DAGSTER_HOME=$PWD/.dagster_home   # keep run history between commands
mkdir -p $DAGSTER_HOME
```

Backfill the last two weeks of daily partitions, then build the rolling summaries. Use your own dates: the range ends the day before yesterday, the latest complete day NYC has published.

```bash
uv run dg launch --assets 'tag:daily' --partition-range '2026-11-25...2026-12-08'
uv run dg launch --assets 'is:materializable and not tag:daily'
```

The backfill is one run: the raw loaders and the daily dbt models each take a whole range at once (`BackfillPolicy.single_run()`). It takes a few minutes, most of it the 311 API. NYC Open Data sometimes returns 503s under load; the ingestion retries with backoff, and a free [app token](https://data.cityofnewyork.us/profile/edit/developer_settings) in `SOCRATA_APP_TOKEN` raises your rate limit.

To browse the graph:

```bash
uv run dg dev    # http://localhost:3000; add -p 3070 if that port is taken
```

While `dg dev` runs, the automation sensor loads the latest complete day at 6am New York time and builds everything downstream.

Run `uv run pytest` to check the lineage this README describes without touching the network.

### Deploy to hosted Dagster

The hosted features in section 7 need the project in a hosted Dagster deployment. On Serverless, each run starts on a fresh disk, so the warehouse moves to [MotherDuck](https://motherduck.com/): set `DUCKDB_PATH=md:nyc_311` and nothing else in the code changes.

```bash
cp .env.example .env   # uncomment DUCKDB_PATH=md:nyc_311 and add a read/write MOTHERDUCK_TOKEN
uv run --env-file .env python -c "import duckdb; duckdb.connect('md:').execute('create database if not exists nyc_311')"
uv run dg plus login
uv run dg plus create env DUCKDB_PATH --from-local-env
uv run dg plus create env MOTHERDUCK_TOKEN --from-local-env
./deploy.sh
```

[`deploy.sh`](deploy.sh) runs `dg plus deploy` from a copy without the gitignored files, because the Serverless build uploads the whole folder, `.env` included.

Then, in the hosted UI, select `tag:daily`, choose **Materialize**, and backfill the last two weeks of partitions. The automation sensor starts on: once the backfill lands it builds the rolling summaries and exports, and from then on it loads each day at 6am New York time. Turn `keep_assets_current` off under **Automation** when the demo is over, or it keeps running every morning.

## Walkthrough

### 1. Lineage is a by-product of defining assets

No file in this project lists lineage edges. Instead:

- dbt models depend on each other through `ref()`, and on the raw tables through `source()`. Each source in [`_sources.yml`](dbt_project/models/staging/_sources.yml) sets `meta.dagster.asset_key` to the key of the asset that loads it, which links the dbt graph to the ingestion assets.
- The ingestion component takes an `upstream:` list, which becomes `deps` on the external source assets.
- The external consumers in [`consumers/defs.yaml`](src/nyc_311_lineage/defs/consumers/defs.yaml) list their `deps` on the marts they read.

Add a dbt model and its lineage shows up with it.

### 2. What does a broken dataset affect?

Say `raw/service_requests` is wrong. Everything downstream of it:

```bash
uv run dg list defs --assets 'key:"raw/service_requests"+'
```

That's 12 assets: the raw table itself and 11 downstream of it, from staging to the Hex dashboard and the Google Sheet. `uv run python main.py` prints the same list without loading any data. Narrow it down:

```bash
# Only the things people outside the data team look at
uv run dg list defs --assets 'sinks(key:"raw/service_requests"+)'

# Only what the ops reporting team owns
uv run dg list defs --assets 'key:"raw/service_requests"+ and owner:"team:ops-reporting"'

# One or two hops, not the whole tree
uv run dg list defs --assets 'key:"raw/service_requests"+2'

# Where does the agency SLA sheet get its data?
uv run dg list defs --assets '+key:"google_sheets/agency_sla_tracker"'
```

Add `--json` for something a script or an agent can read. The same strings work in the UI's asset search and in `dg launch`.

### 3. An incident: the publisher stops filling in `closed_date`

We can't break NYC's API on demand, so [`incidents.py`](src/nyc_311_lineage/incidents.py) simulates it. It blanks a column during ingestion, as if the publisher had stopped populating it. Load the latest partition with it set, the way the 6am automation would:

```bash
SIMULATE_UPSTREAM_INCIDENT=service_requests.closed_date \
  uv run dg launch --assets 'tag:daily' --partition 2026-12-08
```

In the UI, hosted or local, launch the run with the tag `simulate_upstream_incident=service_requests.closed_date` instead. The tag affects only that run, so nothing has to be unset afterwards.

The run fails on purpose. The `closed_requests_have_closed_date` check in [`service_requests/defs.yaml`](src/nyc_311_lineage/defs/ingest/service_requests/defs.yaml) lets up to 1% of a day's rows be closed requests without a closed date, since real data has a few every day. This time every closed request lacks one, about half the day's rows. The check is `blocking: true`, and the component writes, audits and then publishes. So:

- the day's rows are checked before they're written, and `raw.service_requests` keeps its other days untouched;
- the 2026-12-08 partition of every daily dbt model downstream doesn't run, and neither do the rolling summaries, because none of their inputs updated;
- the check result, with the failing row count, is on the asset's page in the UI.

Nothing bad reached the dashboard. But the question is now three questions: which assets, which days, and who notices first?

### 4. Narrow it with column-level lineage

The asset-level answer was 11 assets downstream. But only one column broke. When dbt builds a model, the dbt component reads the compiled SQL and records which upstream columns each output column comes from, as `dagster/column_lineage` metadata. The Python assets in `analytics/` record theirs by hand. [`impact.py`](impact.py) follows that metadata downstream from one column:

```
$ uv run python impact.py raw/service_requests closed_date

Columns built from raw/service_requests.closed_date:

  exports/agency_sla_report                        is_breaching, p90_hours_to_close
  intermediate/int_service_requests_enriched       closed_at, hours_to_close
  marts/agency_sla_breaches                        closed_requests, is_breaching, p90_hours_to_close
  marts/fct_agency_response_times                  closed_requests, median_hours_to_close, p90_hours_to_close, pct_closed
  staging/stg_service_requests                     closed_at
  google_sheets/agency_sla_tracker                 (whole asset, team:ops-reporting)

Downstream of raw/service_requests but not built from closed_date (5):

  analytics/borough_request_forecast
  hex/city_ops_dashboard
  marts/fct_requests_daily
  marts/mart_complaints_vs_weather
  marts/mart_requests_per_capita
```

Half the blast radius. The SLA tracker the ops team reviews would have shown wrong response times. The City Ops dashboard and the forecast use no column built from `closed_date`. Try `borough` instead, and the answer flips: the dashboard is affected and the SLA sheet isn't.

Column lineage follows the columns a value is computed from. It doesn't follow row filters, join keys or `count(*)`, so `fct_requests_daily.requests` records no upstream column. Treat "not built from this column" as a strong hint, not proof.

### 5. Which days, and which deadlines

Partitions answer "which days". In the UI, open `raw/service_requests` and its **Partitions** tab: 2026-12-08 is marked failed and the days before it are green. Every daily model downstream shows the same day missing. The other 13 days were never at risk, so the backfill is one day wide.

Freshness policies answer "who notices first". With the day blocked, nothing new materializes, and the deadlines in `policies.py` go by in order: `raw/service_requests` is overdue at 7am, the marts at 8am, the ops team's export at 9am. The asset catalog shows each one's freshness state, so the cascade is visible without reading a run log. `raw/weather_daily` loaded its day and stays on time. The daily dbt models, weather included, run as one dbt step, which waits for both raw tables.

`tests/test_lineage.py` replays this morning with Dagster's own automation evaluator: at 6:05 the raw and daily assets are requested, after the blocked day nothing else is, and after the backfill the rolling summaries and exports follow.

### 6. Recover

Once the source is fixed (here, unset the variable, or launch without the tag), reload the day. The automation sensor rebuilds the rolling summaries and the export as soon as it lands; without `dg dev` running, launch them yourself:

```bash
uv run dg launch --assets 'tag:daily' --partition 2026-12-08
uv run dg launch --assets 'key:"raw/service_requests"+ and is:materializable and not tag:daily'
```

### 7. The same workflow in hosted Dagster

Everything above runs on open-source Dagster. Hosted Dagster adds the parts that turn this from a script into a routine. Plan availability is from [dagster.io/pricing](https://dagster.io/pricing) and the docs pages linked; check them before you rely on a plan.

| Open-source Dagster | Hosted Dagster |
| --- | --- |
| Column lineage is recorded as metadata; `impact.py` walks it | The asset's **Lineage** tab draws the column graph ([docs](https://docs.dagster.io/guides/build/assets/metadata-and-tags/column-level-lineage); viewing it is hosted only) |
| Select by key, owner, group, kind, tag, code location; `roots()`, `sinks()`, depth | Also select by `column:`, `table_name:`, `column_tag:` and health `status:` ([reference](https://docs.dagster.io/guides/build/assets/asset-selection-syntax/reference); hosted only) |
| Search assets in the UI by key, group, kind | Catalog search, which with the `column:` and `table_name:` filters finds every asset with a given column (Catalog search is listed from the Starter plan) |
| A failed check shows in the UI | An asset alert policy fires on check failures for a selection like `key:"raw/service_requests"+`; on Pro it can notify each asset's owners ([docs](https://docs.dagster.io/guides/observe/alerts/alert-policy-types)) |
| A missed deadline shows as the asset's freshness state | An asset alert policy can also fire when an asset's freshness fails, so the ops team hears about the 9am export before the meeting ([docs](https://docs.dagster.io/guides/observe/alerts/alert-policy-types)) |
| Impact of a code change: diff it yourself | Branch deployments mark what a pull request changed; `changed_in_branch:ANY` selects it, and `changed_in_branch:ANY+` adds everything downstream of the change ([docs](https://docs.dagster.io/deployment/dagster-plus/deploying-code/branch-deployments/change-tracking)) |

### 8. A different failure: the source API is down

The `closed_date` incident is bad data. The other common failure is a step that raises an error. Name `weather_daily:outage` in the same tag, and the weather load fails with an HTTP 503 as if Open-Meteo were down.

Launch this one from the UI, local (`dg dev`) or hosted, so the UI can re-execute it afterwards; a run started with `dg launch` can't be re-executed from failure there. Select the daily assets (`tag:daily`), click **Materialize**, choose the 2026-12-07 partition and add the tag `simulate_upstream_incident=weather_daily:outage` before you launch.

What the run shows:

- `raw__service_requests` succeeds and its checks pass.
- `raw__weather_daily` fails after its retry policy's three attempts. The error's first line is `Exceeded max_retries of 2`; the cause under it is `HTTPError: 503 Server Error: Service Unavailable`, with the stack trace pointing at `weather.py`.
- `dbt_daily` never starts: "Dependencies for step dbt_daily failed: ['raw__weather_daily']. Not executing."

Recover by re-executing the run **from failure** in the UI. Only the weather step and the dbt step run; the 311 data isn't fetched again. The outage applies only to the run that names it, so the re-execution, which inherits the run's tags, sees the API back up. ([`incidents.py`](src/nyc_311_lineage/incidents.py) checks the run's parent ID.)

### 9. Ask an agent instead of clicking

Hosted Dagster runs an MCP server (in beta) at `https://mcp.agent.dagster.cloud/mcp`, so an agent like Claude Code can run every step of this walkthrough for you. Connect it once and sign in with OAuth; the agent gets your own permissions ([docs](https://dagster.io/docs/getting-started/ai-tools/dagster-mcp)):

```bash
claude mcp add --transport http dagster-plus https://mcp.agent.dagster.cloud/mcp
```

The two incidents need different recovery steps. Re-executing the `closed_date` run with the original tag blanks the dates again. Start a new run without the tag (section 6). If you set `SIMULATE_UPSTREAM_INCIDENT` in the environment, unset it first. The simulated weather outage clears on re-execution (section 8).

Then ask in plain words. Each prompt below maps to tools the server exposes:

| Ask | What the agent calls |
| --- | --- |
| "Backfill the daily assets for the last two weeks and tell me when it's done." | `launch_asset_backfill`, then `get_backfill_status` |
| "Simulate missing `closed_date` values for the daily assets on 2026-12-08." | `launch_asset_run` with `simulate_upstream_incident=service_requests.closed_date` |
| "Why did that run fail?" | `get_run_logs`, `list_asset_checks` |
| "Start a new run for the daily assets on 2026-12-08 without the simulation tag." | `launch_asset_run` for the same partition without `simulate_upstream_incident` |
| "Simulate a weather API outage for the daily assets on 2026-12-07." | `launch_asset_run` with `simulate_upstream_incident=weather_daily:outage` |
| "Retry the 2026-12-07 weather run from the failed step." | `rerun_run` with `FROM_FAILURE` |
| "Which assets use `closed_date` from the 311 table?" | `get_column_lineage` on the downstream assets |
| "Alert the ops team when anything downstream of the 311 table fails a check." | `create_or_update_alert_policy` |
| "Open an issue for the incident and link the failed run." | `create_issue`, `add_link_to_issue` |
| "Turn off the automation sensor." | `stop_sensor` |

The answers come from the same lineage, checks and partitions as the UI, so the agent's impact list matches the one in section 4. Writes such as backfills, alert policies and issues use your permissions; give the agent a service user's token instead if it should have fewer.

## Layout

```
dbt_project/                      dbt models, seed and tests (DuckDB)
deploy.sh                         deploys to hosted Dagster Serverless from a clean copy
impact.py                         column-level impact from recorded lineage
src/nyc_311_lineage/
  components/                     SocrataDatasetComponent, ExternalAssetsComponent, DbtSliceComponent
  defs/                           everything that loads into the graph (table above)
  incidents.py                    the simulated upstream change
  paths.py                        DUCKDB_PATH
  policies.py                     partitions, automation conditions and deadlines
tests/test_lineage.py             pins the impact queries and the automation above
```

Data lands in `data/nyc_311.duckdb`. Open it with `duckdb data/nyc_311.duckdb` to look at the marts.
