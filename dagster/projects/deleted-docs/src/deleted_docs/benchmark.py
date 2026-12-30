"""Run the same retrieval probes on the candidate, served index and rebuild."""

import dagster as dg
from deleted_docs.corpus import AFTER, BEFORE, load_pages
from deleted_docs.defs.assets.index import (
    candidate_index,
    current_pages,
    matches_snapshot,
    previous_index,
    published_index,
    source_inventory,
)
from deleted_docs.questions import CURRENT, TUTORIAL, UNRELATED
from deleted_docs.search import CHUNK_SIZE, TOP_K, Index, build, search


def publication(result: dg.ExecuteInProcessResult) -> dict:
    """Confirm the check, run status and downstream materialization all agree."""
    checks = result.get_asset_check_evaluations()
    failures = result.get_step_failure_events()
    if not result.success and not (
        len(checks) == 1
        and not checks[0].passed
        and len(failures) == 1
        and failures[0].event_specific_data.error.cls_name
        == "DagsterAssetCheckFailedError"
    ):
        errors = [e.event_specific_data.error.to_string() for e in failures]
        raise RuntimeError(f"Unexpected Dagster failure: {errors}")

    (check,) = checks
    published = bool(result.asset_materializations_for_node("published_index"))
    if not check.blocking or published != check.passed or published != result.success:
        raise RuntimeError("Publication disagreed with the blocking check")
    return {
        "published": published,
        **{name: value.value for name, value in check.metadata.items()},
    }


def refresh(revision: str, *, reconcile: bool):
    """Run a real blocking check and distinguish rejection from a broken job."""
    result = dg.materialize_to_memory(
        [
            previous_index,
            current_pages,
            candidate_index,
            matches_snapshot,
            published_index,
            source_inventory,
        ],
        run_config={
            "ops": {
                "previous_index": {"config": {"revision": revision}},
                "candidate_index": {"config": {"reconcile": reconcile}},
            },
            "loggers": {"console": {"config": {"log_level": "CRITICAL"}}},
        },
        raise_on_error=False,
    )
    audit = publication(result)
    # A rejected candidate cannot replace the previous index. Readers still see it.
    served = result.output_for_node(
        "published_index" if audit["published"] else "previous_index"
    )
    return result.output_for_node("candidate_index"), served, audit


def measure(index: Index, retired: set[str], clean: Index) -> dict:
    """A result is a chunk. Several results can come from a single page."""
    queries = []
    for question in (*TUTORIAL, *CURRENT):
        hits = search(index, question)
        queries.append(
            {
                "question": question,
                "target": CURRENT.get(question),
                "hits": [
                    {
                        "page": path,
                        "chunk": number,
                        "retired": path in retired,
                        "matches_clean": index[path, number]
                        == clean.get((path, number)),
                    }
                    for path, number in hits
                ],
            }
        )
    rows = [query["hits"] for query in queries]
    return {
        "chunks": len(index),
        "affected": sum(any(hit["retired"] for hit in row) for row in rows),
        "retired_first": sum(bool(row) and row[0]["retired"] for row in rows),
        "retired_hits": sum(hit["retired"] for row in rows for hit in row),
        "total_hits": sum(map(len, rows)),
        "distinct_retired": len(
            {hit["page"] for row in rows for hit in row if hit["retired"]}
        ),
        "target_paths": sum(
            any(hit["page"] == query["target"] for hit in query["hits"])
            for query in queries
            if query["target"]
        ),
        "matching_targets": sum(
            any(
                hit["page"] == query["target"] and hit["matches_clean"]
                for hit in query["hits"]
            )
            for query in queries
            if query["target"]
        ),
        "unrelated_hits": search(index, UNRELATED),
        "queries": queries,
    }


def run() -> dict:
    before, after = load_pages(BEFORE), load_pages(AFTER)
    retired = before.keys() - after.keys()
    clean = build(after)

    # The unguarded baseline would publish exactly the candidate Dagster rejects.
    staged, held, blocked = refresh(BEFORE, reconcile=False)
    _, repaired, repair = refresh(BEFORE, reconcile=True)
    _, unchanged, control = refresh(AFTER, reconcile=False)
    if blocked["published"] or set(blocked["retired_pages"]) != retired:
        raise RuntimeError("Expected the check to catch every retired source")
    if not repair["published"] or not control["published"]:
        raise RuntimeError("A valid refresh was blocked")
    if repaired != clean or unchanged != clean or held != build(before):
        raise RuntimeError("The served index did not match its expected snapshot")

    return {
        "before": BEFORE,
        "after": AFTER,
        "chunk_size": CHUNK_SIZE,
        "top_k": TOP_K,
        "unrelated_question": UNRELATED,
        "checks": {"update": blocked, "repair": repair, "unchanged": control},
        "results": {
            "Update only": measure(staged, retired, clean),
            "While blocked": measure(held, retired, clean),
            "After repair": measure(repaired, retired, clean),
            "Clean rebuild": measure(clean, retired, clean),
        },
    }
