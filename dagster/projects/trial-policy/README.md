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

## Follow the code

1. [The experiment](src/trial_policy/experiment.py) changes the source, skips a refresh, breaks the importer and then repairs it.
2. [The Dagster assets and check](src/trial_policy/components/policy_index_component.py) compare the extracted text with the source and publish the search index only after the check passes.
3. [The support app](src/trial_policy/policy.py) compares the current help center fingerprint with the one saved in the index. A mismatch stops the request before retrieval. This example fingerprints all three pages together, so editing the refund policy can temporarily block a trial answer too.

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
