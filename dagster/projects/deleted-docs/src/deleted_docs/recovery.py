"""Drive a local Dagster sensor and job without a daemon or a live search service."""

import hashlib
import json

import dagster as dg
from deleted_docs.benchmark import publication
from deleted_docs.corpus import AFTER, BEFORE, blob_id, inventory, load_pages
from deleted_docs.defs.assets.index import (
    candidate_index,
    matches_snapshot,
    published_index,
)
from deleted_docs.search import build, verified_view, versions


class LocalRefresh:
    """A single-writer simulation. The feed and publisher inventory arrive separately."""

    def __init__(self, initial: dict[str, str]):
        self.live = build(initial)
        self.cursor = None
        self.expected = {}
        self.feed = {}

        @dg.asset(name="previous_index")
        def previous():
            return self.live

        @dg.asset(name="current_pages")
        def incoming():
            return self.feed

        @dg.asset(name="source_inventory")
        def manifest():
            return self.expected

        job = dg.define_asset_job("refresh_search")
        self.job = dg.Definitions(
            assets=[previous, incoming, manifest, candidate_index, published_index],
            asset_checks=[matches_snapshot],
            jobs=[job],
            resources={"io_manager": dg.mem_io_manager},
        ).resolve_job_def(job.name)

        @dg.sensor(job=self.job)
        def watch(context):
            # A corrected import must be able to retry the same publisher revision.
            received = {p: blob_id(text) for p, text in self.feed.items()}
            state = json.dumps([self.expected, received], sort_keys=True)
            cursor = hashlib.sha256(state.encode()).hexdigest()
            if context.cursor == cursor:
                return dg.SkipReason("No input changes")
            context.update_cursor(cursor)
            return dg.RunRequest()

        self.watch = watch

    def readable(self):
        """Expose only pages that match the publisher's current revision."""
        return verified_view(self.live, self.expected)

    def tick(self, expected: dict[str, str], feed: dict[str, str]) -> dict:
        """Evaluate one sensor tick and execute the requested run in process."""
        self.expected, self.feed = expected.copy(), feed.copy()
        with dg.build_sensor_context(cursor=self.cursor) as context:
            tick = self.watch.evaluate_tick(context)
        if not tick.run_requests:
            return {"status": "skipped"}

        before = versions(self.live)
        (request,) = tick.run_requests
        result = self.job.execute_in_process(
            run_config={
                **request.run_config,
                "loggers": {"console": {"config": {"log_level": "CRITICAL"}}},
            },
            raise_on_error=False,
        )
        check = publication(result)
        published = check["published"]
        if published:
            self.live = result.output_for_node("published_index")
        self.cursor = tick.cursor
        after = versions(self.live)
        return {
            "status": "published" if published else "blocked",
            "updated": sorted(p for p in after if before.get(p) != after[p]),
            "removed": sorted(before.keys() - after.keys()),
            "reused": sum(before.get(p) == after[p] for p in after),
            "available": len(versions(self.readable())),
            "check": check,
        }


def replay_recovery() -> list[dict]:
    """Lose a live file in transit, repair the feed, then poll it again."""
    loop = LocalRefresh(load_pages(BEFORE))
    expected = inventory(AFTER)
    pages = load_pages(AFTER)
    partial = pages.copy()
    del partial["reference.md"]
    return [loop.tick(expected, feed) for feed in (partial, pages, pages)]
