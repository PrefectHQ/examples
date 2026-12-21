# Why does the support agent still promise 30 days?

Dagster 1.13.34 · Python 3.12 · [uv](https://docs.astral.sh/uv/)

Kite & Key, a fictional company, shortens its free trial from 30 days to 14. A customer asks, “How long is the free trial if I sign up today?” The support agent cites the right page and gives the old answer.

This example shows why a blocking asset check and a check at answer time solve two different problems. Dagster stops a broken import from replacing the search index. The previous index stays online. The support app needs to decide whether it can still use that index.

## Watch the recorded conversation

Open [results/index.html](results/index.html) **locally** in your browser after cloning the repo. GitHub displays the file as source. Use the arrow keys or **Next step** to move through the five answers. Expand **Technical details** to see the source text, the imported text and the Dagster run ID.

The HTML is self-contained. You can view it offline without installing Python or providing credentials.

## Run the pipeline

From the repository root, run

```sh
cd dagster/projects/trial-policy
uv run --locked --python 3.12 python main.py
```

The first run installs dependencies. Each run uses a temporary directory and executes the Dagster assets, checks and sensor in process. The default run uses a simple keyword match to pick a passage and replays saved responses only when the complete prompt matches. It needs no API key, model download or Dagster deployment.

| Step | Current policy | Search copy | Customer response |
| --- | --- | --- | --- |
| Original policy | 30 days | 30 days | 30 days, citing `trial.md@v1` |
| Missed refresh | 14 days | 30 days | 30 days, citing `trial.md@v1` |
| Import fails its check | 14 days | 30 days | 30 days, still citing `trial.md@v1` |
| App checks the version | 14 days | 30 days | Asks for confirmation and skips generation |
| Import repaired | 14 days | 14 days | 14 days, citing `trial.md@v2` |

The failed check in step three is intentional. The command exits successfully only if all five outcomes match the experiment.

## Trace the wrong answer

1. [The importer](src/trial_policy/components/policy_index_component.py) drops everything after the first paragraph, including the new trial length. The blocking `matches_source` check fails and the `search_index` asset never starts.
2. In [the recording](results/trace.json), compare the `blocked` and `guarded` steps. Both have the same old `index_sha256`. The first lets the model answer. The second compares the current help center fingerprint with the fingerprint stored in that index and returns a fixed message before search or generation.
3. [The experiment](src/trial_policy/experiment.py) repairs the importer. Dagster validates the extracted pages and replaces the index atomically. The [support app](src/trial_policy/policy.py) can now use the new text with the same question, instructions and model.

This small example fingerprints all three help pages together. Even a change to the refunds page can temporarily block a trial answer. A match tells you which snapshot was indexed. It cannot establish that the policy itself is correct.

## Check the definitions and tests

From this folder, run

```sh
uv run --locked dg check defs
uv run --locked python -m unittest discover -v
```

## Optional live experiment

The saved conversation used [MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) to rank three help pages by cosine similarity and Claude Opus 5.5 to answer from one labeled passage. The prompt excludes the expected answer.

To repeat the live experiment, supply `ANTHROPIC_API_KEY` through your environment with access to `claude-opus-5-5`. This command downloads the pinned MiniLM files on first use and makes **four billable requests** to Anthropic.

```sh
uv run --locked --extra live python -m trial_policy.experiment --output my-run
```

Choose a fresh output directory each time. The runner saves the evidence in `trace.json` before validating the answers. Wording can vary. A successful verification also writes a standalone `index.html` replay. No support tickets or notifications are sent.
