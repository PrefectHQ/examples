# Build your first Dagster context pipeline with a coding agent

Dagster 1.13.34 · Python 3.12 · [uv](https://docs.astral.sh/uv/getting-started/installation/)

A customer asks, “How much is standard shipping?” The [help center export](src/first_context_pipeline/articles.json) has two answers. The published FAQ says $5. A draft holiday promotion says shipping is free.

What if the [shipping rate](src/first_context_pipeline/shipping_rates.json) goes up to $7 before anyone updates the FAQ? Filtering out drafts would still leave the assistant quoting $5.

Use a coding agent to build a Dagster asset and three checks that decide what reaches a support assistant. The pipeline runs locally and prints the prompt. You don't need a model API key or Dagster deployment.

## Set up the project

```sh
git clone --depth 1 https://github.com/PrefectHQ/examples.git
cd examples/dagster/projects/first-context-pipeline
uv sync --locked --python 3.12
```

To try the finished example, skip to [Run the pipeline](#run-the-pipeline).

## Build it with your coding agent

In this fresh checkout, move the worked solution outside the folder Dagster loads. That leaves both inputs, the prompt formatter and the tests in place. Install the [official Dagster skill](https://github.com/dagster-io/skills/tree/release-stable/plugins/dagster/skills/dagster-expert) in this project with `npx` (included with Node.js).

```sh
mv -i src/first_context_pipeline/defs/faq.py faq_reference.py
npx --yes skills add https://github.com/dagster-io/skills/tree/release-stable/plugins/dagster/skills/dagster-expert -a codex -y
```

For Claude Code, replace `-a codex` with `-a claude-code`. Start a new session in `first-context-pipeline` and paste this prompt.

```text
Use the dagster-expert skill. Read src/first_context_pipeline/defs/support.py,
both JSON files, main.py and the tests. Leave faq_reference.py alone.
Create only src/first_context_pipeline/defs/faq.py.

Write a Dagster asset called faq_context that takes help_articles and returns
only the rows with status "published". Keep all fields and the original order.
Use the Articles type so checks can inspect null fields. Keep incomplete rows.
Set deps=[shipping_rates] and automation_condition=dg.AutomationCondition.eager()
so a new rate triggers another check even if the articles haven't changed.

Add three asset checks on faq_context.
1. ready_for_support blocks empty lists, unpublished rows and missing, null or
   blank IDs, questions or answers. Report article_count and invalid_ids.
2. shipping_price_matches blocks unless the published shipping answer quotes
   exactly one dollar price matching shipping_rates["standard"]. Load the
   rates with additional_ins. Compare the whole price, so $50 won't match $5.
   Report expected_price and quoted_prices in the check metadata.
3. recently_reviewed warns without blocking. Report stale_ids for missing or
   invalid reviewed_on dates or articles last reviewed more than 90 days
   before the sample export on 2026-12-01. Use AssetCheckSeverity.WARN.

Run uv run --locked dg check defs and uv run --locked python -m unittest -v.
Explain which answer reaches the assistant and why.
```

## Run the pipeline

```sh
uv run --locked python main.py
```

Dagster materializes four assets in memory. You should see a warning followed by the two published articles and their source IDs.

```text
ready_for_support passed
recently_reviewed WARN: tracking
shipping_price_matches passed
Answer from the FAQ and cite the article ID.
[shipping] How much is standard shipping? Standard shipping costs $5 per order.
[tracking] Where is my tracking link? Open the shipping confirmation email.
```

The published shipping price matches the rate, so the assistant gets the $5 answer. The tracking article is overdue for review as of the sample export date. Its warning lets the support team know to review it while the answer stays available.

## Test a price change

```sh
uv run --locked python -m unittest -v
```

The tests raise the rate to $7 in memory. The $5 FAQ still passes `ready_for_support`, but `shipping_price_matches` fails and Dagster skips `support_prompt`. A separate test sets an answer to `null` and checks that `ready_for_support` identifies the article.

## View the assets and checks

```sh
uv run --locked dg dev
```

Open the local URL printed in your terminal. In the asset graph, materialize all four assets together. Select `faq_context` and open **Checks** to see the two passing checks and the tracking warning. The in-memory run from `main.py` doesn't write to this UI.

## Optional — Keep it running

1. Open **Automation → Schedules and sensors** and turn on `default_automation_condition_sensor`. Wait for its first evaluation.
2. Change `"$5"` to `"$7"` in [shipping_rates.json](src/first_context_pipeline/shipping_rates.json). Materialize only `shipping_rates` in the UI so Dagster reads the new price.
3. Wait for the next evaluation. Open the checks on `faq_context`. The price check now shows the $7 rate and the $5 quote. The run fails and no new prompt is produced.
4. To reset the example, restore `"$5"` and materialize all four assets together. Confirm that both blocking checks pass and `support_prompt` has a new materialization. Press Ctrl+C in your terminal to stop Dagster.

`faq_context` uses `AutomationCondition.eager()` to react to either source. The prompt also requires `all_deps_blocking_checks_passed()` so a failed price check keeps the automation from retrying the prompt against that same FAQ.
