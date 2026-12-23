# Build and serve SEC filing context with Dagster and FastMCP

Tested with Python 3.12 and 3.14, Dagster 1.13.35, FastMCP 4.2.11 and DuckDB 2.0.1. Use [uv](https://docs.astral.sh/uv/). Run commands from `stacks/context-engineering`.

An agent compares two companies' net margins and picks the one at 43 percent over the one at 25. Both numbers match the filings. But the first company sold a business that quarter, and most of its profit is the gain on that sale. Without it, the margin is 10 percent.

This example turns 10-Qs into a searchable index with Dagster, serves it with FastMCP and gives the agent two things that a list of tools leaves out: how old the data is, and a guide to where it misleads. It runs on your machine with no API key or cloud account.

The three filings in [sample_filings](sample_filings/) are synthetic. We wrote them for this example, and the companies don't exist.

## Run it

```sh
uv sync --locked
uv run --locked python main.py
```

The first run downloads DuckDB's [full-text search extension](https://duckdb.org/docs/current/core_extensions/full_text_search). [The script](main.py) builds the index in a temporary folder and asks the server questions through an MCP client.

```text
Build         3 filings, 18 chunks, 1 without a section label
Net margin    SAMPLE-TOOLS 43%, SAMPLE-BANK 25%
Data guide    skill://data-guide/SKILL.md says to check for a sale
Filing text   SAMPLE-TOOLS-2026Q3-002: $214M of the $914M is the business
No refresh    stale, 48.0 hours old
Empty build   refused, the last good index still answers
Rebuild       fresh, 0.0 hours old
```

## Build the index in Dagster

```sh
uv run --locked dg dev
```

Open the printed URL, go to **Assets** and select **Materialize all**. To build without the UI, run `uv run --locked dg launch --assets '*'`. Both write to `data/`.

| Asset | What it does |
| --- | --- |
| `raw_filings` | Copies the sample 10-Qs, or downloads real ones, and records the time. |
| `filing_chunks` | Splits the text and labels each chunk from its part and item number. |
| `search_index` | Adds a BM25 keyword index and [the metrics](src/filings_context/metrics.sql). |
| `published_manifest` | Copies the index to `data/published/`, then replaces `manifest.json` in one step. The manifest holds the build time and a checksum. |

Three [checks](src/filings_context/defs/checks.py) run with them. `build_is_not_empty` stops the run before anything is published. `chunks_have_a_section` counts chunks with no label and warns when they pass 10 percent. The sample build has one. `filings_have_metrics` warns when a filing has no revenue or no net margin.

The build time is when `raw_filings` ran. Rerunning only the last asset can't make old filings look new.

## Ask from Claude Code

The folder has an [.mcp.json](.mcp.json) that starts the server for you. Build the index first. Then start Claude Code here with the guide turned off and approve the `sec-filings` server.

```sh
SERVE_DATA_GUIDE=0 claude --model sonnet
```

```text
Using only the sec-filings tools, how profitable was SAMPLE-TOOLS last quarter
compared with SAMPLE-BANK?
```

Watch which tools it calls. If it stops at `get_metric`, it reports 43 percent against 25 and never sees the sale. In our runs on December 23, 2026, Sonnet stopped there 5 times out of 5. Opus kept reading and found the sale without the guide, so your result depends on the model.

Exit, run `claude --model sonnet` and ask again. This time the server also offers [the data guide](src/filings_context/skills/data-guide/SKILL.md) as a skill, which you can load yourself with `/sec-filings:data-guide`. It tells the agent to look for a business that was sold before it compares margins. The search finds the split, and SAMPLE-BANK comes out ahead, 25 percent to 10.

The guide covers a second trap. Ask what SAMPLE-BANK said about credit conditions in its MD&A section, and a search with `section` set to `mdna` returns nothing, because this bank files that discussion under `financial_statements`.

Skills from MCP servers need Claude Code 2.1.331 or later, and some plans have them off. See [where they work](https://code.claude.com/docs/en/mcp#use-skills-from-mcp-servers). If yours doesn't show the skill, add `@sec-filings:skill://data-guide/data-traps.md` to your question.

To see what the server offers without an agent, run

```sh
uv run --locked fastmcp list .mcp.json --skills
```

## Break it

Pretend the pipeline stopped two days ago.

```sh
uv run --locked age-manifest 48
```

Ask Claude for SAMPLE-BANK's quarterly net margin. The number is the same, but the answer now carries `"manifest_stale": true` and `"manifest_age_hours": 48.0`. The limit is 36 hours, which allows for one daily run plus half a day.

Now give the pipeline an empty source.

```sh
mkdir -p empty && echo '[]' > empty/filings.json
FILINGS_DIR=empty uv run --locked dg launch --assets '*'
```

The run fails at `build_is_not_empty`. `data/published/manifest.json` doesn't change, so the server keeps answering from the last good index and keeps saying that it's stale.

## Fix it

```sh
uv run --locked dg launch --assets '*'
```

Ask again. `manifest_stale` is `false`. The server reads the manifest on every call, so you don't need to restart it. To keep it fresh, turn on `daily_refresh` under **Automation** while `dg dev` is running.

## Use real filings

Copy `.env.example` to `.env`, set `FILINGS_SOURCE=sec` and set `SEC_USER_AGENT` to your name and email. SEC [asks automated clients for a contact](https://www.sec.gov/os/accessing-edgar-data), so the run fails with an error until you set it. The next build downloads the 10-Qs for September 30, 2026 from JPMorgan Chase, Bank of America and Caterpillar. Change the list in [sec.py](src/filings_context/sec.py). Git ignores `.env`, so your email stays on your machine.

The build makes about 1,250 chunks, and `chunks_have_a_section` warns that 47 percent have no label. That's expected. JPMorgan doesn't put item headings on its financial statements or its MD&A, so a search of JPM with `section` set to `mdna` returns nothing.

Our first real build passed every check and was wrong. The parser took the table of contents for the filing and mislabeled about 770 chunks of the two banks' text, and two companies had no net margin because they use other tags. We fixed the parser and the tags, and added `filings_have_metrics`. Expect to do the same for companies you add.

To use your own documents, point `FILINGS_DIR` at a folder with the same layout as `sample_filings`. Then change the labels in [parse.py](src/filings_context/parse.py) and write down the traps you find in [data-traps.md](src/filings_context/skills/data-guide/data-traps.md).

## Run the tests

```sh
uv run --locked dg check defs
uv run --locked pytest
```

The tests use only the sample filings. They need no network once the DuckDB extension is installed.
