# Can search still find a deleted tutorial?

Dagster 1.13.35 · Python 3.12 · [uv](https://docs.astral.sh/uv/)

A refresh can process every incoming file successfully and still leave deleted
pages in search. This example replays [a real documentation change](https://github.com/dagster-io/dagster/pull/32198)
in a small local index. It uses a Dagster asset check to catch the error before
publication and shows what a reader can still retrieve until the index is repaired.

## Run it

From the repository root, run

```sh
cd dagster/projects/deleted-docs
uv run --locked --python 3.12 python main.py
```

The first run installs dependencies. The two documentation snapshots ship with
the example. Search is local and needs no model, keys, database or deployment.
The first candidate **should fail** its check. The command verifies that Dagster
skipped publication, runs the repair and exits successfully if the replay worked.

## Results

| Index searched | Questions with a deleted page in the top five | Hits from deleted pages | Target paths found | Targets with matching content |
| --- | ---: | ---: | ---: | ---: |
| Update only, before the check | 6/10 | 22/50 | 5/5 | 5/5 |
| Previous index still served while blocked | 6/10 | 22/50 | 5/5 | 2/5 |
| Published after repair | 0/10 | 0/50 | 5/5 | 5/5 |
| Clean rebuild from current pages | 0/10 | 0/50 | 5/5 | 5/5 |

Five [questions](src/deleted_docs/questions.py) deliberately target the retired
tutorial. A deleted page ranked first for all five. The other five questions each
have an expected surviving page. One of those questions, “How do I orchestrate dbt
Cloud jobs?”, returned the correct page first and a deleted tutorial passage third
in the update-only candidate. Looking only at the first result would miss that case.

Each hit is a passage. Several hits can come from one page. A target path counts
if it appears anywhere in the first five results for its question. As a follow-up,
we also checked whether at least one passage on that path had the same position
and indexed tokens as the clean rebuild. Three target pages had been edited, so
their old paths were still right while their returned passages differed.

One extra, unrelated query (“Kubernetes pod eviction thresholds”) returned three
passages in every condition because they mention Kubernetes. This query is outside
the ten above. Removing retired pages does not guarantee relevant results.

## How the refresh works

1. **Stage.** Start with 16 pages. The next snapshot has eight unchanged pages,
   three edits and five deletions. Replacing all chunks for each incoming page
   handles edits, but none of the 11 files says to remove the five missing pages.
   The candidate contains 143 chunks, including 36 from retired pages.
2. **Check.** The [blocking check](src/deleted_docs/defs/assets/index.py) builds
   an expected index from the full current snapshot. It compares chunk IDs and
   content, even for passages no question happens to retrieve. A mismatch stops
   Dagster from materializing `published_index`. The replay models an application
   that continues serving the last successful index, which still has 144 chunks.
3. **Repair.** The refresh drops chunks whose sources are absent, then runs the
   same check. Dagster publishes the remaining 107 chunks in memory. They match
   the clean rebuild exactly. Refreshing the current snapshot against itself
   also passes, with no deletions required.

Only infer deletions from a **complete source inventory**. For a partial feed,
use explicit deletion records or obtain a complete manifest first. If readers
must lose access immediately, enforce that at query time too. A failed refresh
doesn't revoke access to a previously published index.

## Reproduce or inspect individual hits

```sh
uv run --locked python main.py --json > results.json
uv run --locked python -m unittest discover -s tests -v
uv run --locked dg list defs
```

The JSON includes both revisions, check metadata, publication outcomes and
ranked source paths with zero-based chunk numbers. [Search](src/deleted_docs/search.py)
drops opening YAML front matter, then splits the Markdown body, including links
and code, into nonoverlapping chunks of 120 lowercase ASCII word or number tokens.
It uses BM25 (`k1=1.2`, `b=0.75`), unique query terms after stop-word removal and
up to five positive scores. Ties break by path and chunk number.

The questions and ranking settings were fixed before the run. These counts
describe retrieval for one deliberately selected change and ten probes. They
cannot estimate the frequency of stale answers in a live AI assistant. The
example never queries Dagster's production search or generates an answer.

## Source data

[corpus.json](src/deleted_docs/corpus.json) contains the unmodified Markdown from
`docs/docs/integrations/libraries/dbt/` in [the parent](https://github.com/dagster-io/dagster/tree/bae286c9f9990d9043b5a6393a78687a15a8f8eb/docs/docs/integrations/libraries/dbt)
and [the merged revision](https://github.com/dagster-io/dagster/tree/7661c4f9ac76f48dd0bbfd917ff3e830149ffbab/docs/docs/integrations/libraries/dbt)
of dagster-io/dagster PR #32198, under the [Apache License 2.0](../../../LICENSE).
The two snapshots share identical files by Git blob ID. The tests verify those
IDs. The loader treats all examples in those pages as text.

To regenerate the fixture from a local Dagster Git clone containing both commits,
run `python rebuild_fixture.py /path/to/dagster`. There is no need to check out
either revision.
