---
name: data-guide
description: How to search the 10-Q index and read its metrics without drawing the wrong conclusion. Read before answering a question about how profitable a company is or what it said or reported, and again before concluding that a filing says nothing about a topic.
---

# SEC filings data guide

1. Pick the tool. Use `search_filings` for what a company said. Use `get_metric`
   for revenue and net margin.
2. Search with a few plain keywords and the ticker. The search matches words, not
   meaning, so try a synonym if the first query misses.
3. Read `context` in every answer. If `manifest_stale` is true, tell the user how
   old the data is (`manifest_age_hours`) before you answer.
4. Cite the `chunk_id` and `source` of each passage you use.
5. Before you compare net margins, or say that a filing doesn't mention something,
   read [data-traps.md](data-traps.md).

If `source` starts with `sample_filings/`, the filing is synthetic. Say so.
