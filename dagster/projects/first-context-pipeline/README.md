# Build your first Dagster context pipeline with a coding agent

Dagster 1.13.34 · Python 3.12 · [uv](https://docs.astral.sh/uv/getting-started/installation/)

A customer asks, “How much is standard shipping?” The [help center export](src/first_context_pipeline/articles.json) has two answers. The published FAQ says $5. A draft holiday promotion says shipping is free.

Build the part of a support app that decides which articles an AI assistant gets to read. You'll use a coding agent to write a Dagster asset and a check. The pipeline runs locally and prints the exact prompt the app could send to a model. It needs no model API key or Dagster deployment.

## Set up the project

```sh
git clone --depth 1 https://github.com/PrefectHQ/examples.git
cd examples/dagster/projects/first-context-pipeline
uv sync --locked --python 3.12
```

To try the finished example, skip to [Run the pipeline](#run-the-pipeline).

## Build it with your coding agent

In this fresh checkout, move the worked solution outside the folder Dagster loads. That leaves the input, the prompt formatter and the tests in place. Install the [official Dagster skill](https://github.com/dagster-io/skills/tree/release-stable/plugins/dagster/skills/dagster-expert) in this project with `npx` (included with Node.js).

```sh
mv -i src/first_context_pipeline/defs/faq.py faq_reference.py
npx --yes skills add https://github.com/dagster-io/skills/tree/release-stable/plugins/dagster/skills/dagster-expert -a codex -y
```

For Claude Code, replace `-a codex` with `-a claude-code`. Start a new session in `first-context-pipeline` and paste this prompt.

```text
Use the dagster-expert skill. Read src/first_context_pipeline/defs/support.py,
the sample articles and the tests. Leave faq_reference.py alone.
Create only src/first_context_pipeline/defs/faq.py.

Write a Dagster asset called faq_context that takes help_articles and returns
only the rows with status "published". Keep all fields and the original order.
Keep incomplete published rows so the check can catch them.

Add a blocking asset check called ready_for_support on faq_context. Fail if
the list is empty, a row isn't published, or any id, question or answer is
missing or blank. A failed check must prevent support_prompt from running.

Run uv run --locked dg check defs and uv run --locked python -m unittest -v.
Explain which answer reaches the assistant and why.
```

## Run the pipeline

```sh
uv run --locked python main.py
```

Dagster materializes the three assets in memory. You should see the two published articles and their source IDs.

```text
ready_for_support passed
Answer from the FAQ and cite the article ID.
[shipping] How much is standard shipping? Standard shipping costs $5 per order.
[tracking] Where is my tracking link? Open the shipping confirmation email.
```

The `help_articles` asset reads all three records. Your `faq_context` asset filters out the promotion. Dagster runs `ready_for_support` before `support_prompt` can format the remaining answers.

## See the check block a bad answer

```sh
uv run --locked python -m unittest -v
```

All three tests should pass. In `test_blank_answer_blocks_the_downstream_asset`, the shipping answer is blank but the tracking answer is still valid. The test passes only if the check fails and Dagster skips `support_prompt`. The test changes the data in memory, so you can rerun the example without resetting the sample file.
