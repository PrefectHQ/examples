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

## What if a file goes missing in transit?

A missing page can mean the author deleted it or the importer dropped it.
A check that compares the index only with the import accepts both. Try a second
replay that gets the expected paths and Git blob IDs from the publisher's
snapshot before reading the import.

```sh
uv run --locked python main.py --recovery
```

| Import | Dagster action | What a reader can access |
| --- | --- | --- |
| Missing `reference.md` | Block publication | Eight unchanged pages |
| Corrected feed at the same revision | Publish | All 11 current pages |
| Identical feed and revision | Skip | The same 11 pages |

The [local replay](src/deleted_docs/recovery.py) drives three Dagster sensor
ticks and runs the requested job in process. The sensor tracks both the publisher
inventory and the received files so a repaired import can trigger another run
without a new commit. The importer supplies the correction. The sensor does
not fetch missing files.

The two replays use different serving policies. The default keeps serving the
whole previous index after a failed check. In recovery mode, the application
also filters that index against the publisher inventory at read time. It hides
retired and outdated pages while keeping verified pages available. This is a
single-writer example with an in-memory index and cursor. It runs without a
daemon or external search service.

## Results from the default replay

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
and exact Markdown as the clean rebuild. Three target pages had been edited, so
their old paths were still right while their returned passages differed.

One extra, unrelated query (“Kubernetes pod eviction thresholds”) returned three
passages in every condition because they mention Kubernetes. This query is outside
the ten above. Removing retired pages does not guarantee relevant results.

## How the refresh works

1. **Stage.** Start with 16 pages. The next snapshot has eight unchanged pages,
   three edits and five deletions. Staging reuses unchanged passages and splits
   only new or edited pages. The update alone leaves five retired pages behind.
   The candidate contains 143 chunks, including 36 from retired pages.
2. **Check.** The [blocking check](src/deleted_docs/defs/assets/index.py) builds
   an expected index from the entire import for validation. It compares every
   path and file version with the publisher inventory, then checks chunk IDs and
   exact text. For example, search treats `--cpu=50%` and `--cpu=50` alike,
   but the check detects the missing percent sign. A mismatch stops
   Dagster from materializing `published_index`. The replay models an application
   that continues serving the last successful index, which still has 144 chunks.
3. **Repair.** The refresh drops chunks whose sources are absent, then runs the
   same check. Dagster publishes the remaining 107 chunks in memory. They match
   the clean rebuild exactly. Refreshing the current snapshot against itself
   also passes, with no deletions required.

The [fixture](src/deleted_docs/corpus.py) stores the publisher's complete
path-to-blob mapping separately from the page text. In an integration, get this
mapping from a trusted source such as a pinned Git tree. Deriving it from the
import itself would hide missing pages. A stale or incomplete publisher
inventory can still produce incorrect decisions.

## Reproduce or inspect individual hits

```sh
uv run --locked python main.py --json > results.json
uv run --locked python -m unittest discover -s tests -v
uv run --locked dg list defs
```

The JSON includes both revisions, check metadata, publication outcomes and
ranked source paths with zero-based chunk numbers. [Search](src/deleted_docs/search.py)
keeps the original Markdown in consecutive passages. Each passage contains up
to 120 ASCII word or number tokens from the body. Opening YAML front matter
stays in the first passage but contributes no search terms. Only ranking uses
lowercase terms and BM25 (`k1=1.2`, `b=0.75`), unique query terms after stop-word removal and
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
