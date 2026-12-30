# Why does the support agent still promise 30 days?

Dagster 1.13.34 · Python 3.12 · [uv](https://docs.astral.sh/uv/)

Kite & Key cuts its free trial from 30 days to 14. The support app still quotes 30 days and cites the right page. What went wrong?

## Run it locally

From the repository root, run

```sh
cd dagster/projects/trial-policy
uv run --locked --python 3.12 python main.py
```

The first run installs the dependencies. Each run starts with a temporary help center and runs the Dagster sensor, assets and blocking check in one Python process. The app ranks three pages by keyword counts and reads the number of days from the retrieved text. You don't need an API key, a model download or a Dagster deployment.

```text
Step                 Policy   Index   Check        Answer
Original policy       30d      30d   Passed       30 days [trial.md@v1]
Missed refresh        14d      30d   No refresh   30 days [trial.md@v1]
Broken import         14d      30d   Failed       30 days [trial.md@v1]
Guard enabled         14d      30d   No refresh   Ask support
Repaired import       14d      14d   Passed       14 days [trial.md@v2]
```

**The failed check is intentional.** The importer drops everything after the heading. Dagster stops the bad update, leaving the 30-day index available. The next row shows what changes when the app checks the source fingerprint before answering. The index is identical, but the app now withholds the stale number.

Try changing the new policy to seven days. Which rows should change?

```sh
uv run --locked --python 3.12 python main.py --days 7
```

The command exits successfully only if all five stages behave as expected.

## Try two versions of your own trial policy

Can the app answer while its search index is out of date? Give it the Markdown that originally went into the index first, then the current version. From this folder, try the [old policy](policies/indexed.md) and [updated policy](policies/current.md).

```sh
uv run --locked python main.py --compare-policies policies/indexed.md policies/current.md
```

```text
How long is the free trial?
Step              In index       App answer     Dagster check
Before refresh    30 days        Ask support    Pending
After refresh     14 days        14 days        Passed
```

The app compares the current page with the fingerprint published alongside the index. Even if the number stays the same, a text edit makes the app withhold its answer until Dagster validates and publishes the new copy. Identical inputs give one `Unchanged` row.

Now try a [policy with two different answers](policies/conflicting.md).

```sh
uv run --locked python main.py --compare-policies policies/indexed.md policies/conflicting.md
```

Dagster blocks the update. The index still contains 30 days, but the app keeps saying `Ask support`. If the old policy also fails validation, the example starts with an empty index.

**Using your own files.** Replace both paths with local UTF-8 `.md` or `.markdown` files. Put one plain sentence such as `The free trial lasts 14 days.` or `Free trial: 1 day` on its own line. Use a positive whole number of up to four digits. Keep other time periods, extra trial rules, fenced code and HTML comments out of the file. This small parser checks a supported format. It cannot interpret arbitrary policy language or decide whether the company chose the right terms.

The command reads the files once, builds a temporary index and discards it when the command ends. It leaves both inputs unchanged. After dependency installation, it runs locally without a model, credentials or a hosted service.

## Should a refund edit block a trial answer?

Kite & Key shortens the refund window from seven days to five. The free trial still lasts 14 days. Run both checks against the same index before the edit, while the index is behind, and after Dagster refreshes it.

```sh
uv run --locked --python 3.12 python main.py --compare-guards
```

```text
Step             Question         Whole index     Per page
Original         Trial length     14 days         14 days
Original         Refund window    7 days          7 days
Refunds edited   Trial length     Ask support     14 days
Refunds edited   Refund window    Ask support     Ask support
Refreshed        Trial length     14 days         14 days
Refreshed        Refund window    5 days          5 days
```

Both checks withhold the old refund window. The per-page check can still answer the trial question because the trial page hasn't changed.

Dagster publishes each source page's fingerprint alongside the index after the blocking check passes. The app knows which single page each of these two questions needs. It compares that page's current fingerprint with the published one and reads only that page. A missing page or fingerprint sends the question to support.

For open-ended search, a change to another page could affect which result ranks first. Keep the whole-index check when you can't identify every source the answer depends on. The original walkthrough and optional model runs use that check.

## Follow the code

1. [The experiment](src/trial_policy/experiment.py) changes the source, skips a refresh, breaks the importer and then repairs it.
2. [The Dagster assets and check](src/trial_policy/components/policy_index_component.py) compare the extracted text with the source and publish the search index only after the check passes.
3. [The support app](src/trial_policy/policy.py) checks the whole help center before searching or checks a single page for a question with a known source.

## Watch the sensor in Dagster

The walkthrough uses a temporary help center. To keep one open while you edit the policy, start a local Dagster instance with the live embedding dependencies and webserver.

```sh
export TRIAL_STATE="$(mktemp -d)"
uv run --locked python - <<'PY'
import os
from pathlib import Path
from trial_policy.experiment import change_policy

change_policy(Path(os.environ["TRIAL_STATE"]), "v1", 14)
PY
echo "$TRIAL_STATE/help.json"
uv run --locked --extra live --with dagster-webserver==1.13.34 dg dev
```

In the Dagster UI, turn on `policy_changed` under **Automation**. The first refresh downloads MiniLM if needed. No Claude key is required. After `refresh_index` succeeds, change the refund window in the printed file from 7 days to 5. Wait for the next successful refresh, then change it back to 7. Compare `page_sha256` on the three `search_index` materializations. Only the refund fingerprint should change.

## Optional model runs

To read the original Claude answers in your terminal, run `uv run --locked python main.py --replay`. This validates and prints the [saved trace](results/trace.json) without making any requests.

To generate fresh answers, set `ANTHROPIC_API_KEY` in your environment with access to `claude-opus-5-5`. The following command downloads the pinned [MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) files on first use and makes **four billable requests** to Anthropic. The app skips Claude when the fingerprints disagree.

```sh
uv run --locked --extra live python -m trial_policy.experiment --output my-run
```

Choose a fresh output directory each time. The runner saves the prompts, answers, retrieval scores and Dagster checks in `my-run/trace.json` before verifying them. Wording can vary.

## Run the tests

```sh
uv run --locked dg check defs
uv run --locked python -m unittest discover -v
```
