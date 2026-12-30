"""Refresh a local search index from an authoritative, complete list of pages."""

from deleted_docs.corpus import AFTER, BEFORE, blob_id, inventory, load_pages
from deleted_docs.search import Index, build, update_only

import dagster as dg


class Source(dg.Config):
    revision: str = BEFORE


@dg.asset
def previous_index(config: Source) -> Index:
    """Index available to readers before the refresh."""
    return build(load_pages(config.revision))


@dg.asset
def current_pages() -> dict[str, str]:
    """Pages supplied by the importer. The check verifies completeness."""
    return load_pages(AFTER)


@dg.asset
def source_inventory() -> dict[str, str]:
    """Authoritative paths and Git blob IDs at the target revision."""
    return inventory(AFTER)


class Refresh(dg.Config):
    reconcile: bool = True


@dg.asset
def candidate_index(
    previous_index: Index, current_pages: dict[str, str], config: Refresh
) -> Index:
    """Stage an update, optionally dropping chunks for pages absent from the snapshot."""
    staged = update_only(previous_index, current_pages)
    if config.reconcile:
        return {key: chunk for key, chunk in staged.items() if key[0] in current_pages}
    return staged


@dg.asset_check(
    asset=candidate_index,
    additional_ins={"current_pages": dg.AssetIn(), "source_inventory": dg.AssetIn()},
    blocking=True,
)
def matches_snapshot(
    candidate_index: Index,
    current_pages: dict[str, str],
    source_inventory: dict[str, str],
) -> dg.AssetCheckResult:
    """Look for extra, missing and outdated chunks independently of search ranking."""
    missing_pages = source_inventory.keys() - current_pages.keys()
    unexpected_pages = current_pages.keys() - source_inventory.keys()
    wrong_version = sorted(
        p
        for p in source_inventory.keys() & current_pages.keys()
        if blob_id(current_pages[p]) != source_inventory[p]
    )
    expected = build(current_pages)
    extra = candidate_index.keys() - expected.keys()
    missing = expected.keys() - candidate_index.keys()
    changed = sum(
        candidate_index[key] != expected[key]
        for key in expected.keys() & candidate_index.keys()
    )
    retired = sorted({path for path, _ in extra if path not in source_inventory})
    return dg.AssetCheckResult(
        passed=not (
            extra
            or missing
            or changed
            or missing_pages
            or unexpected_pages
            or wrong_version
        ),
        metadata={
            "missing_pages": dg.MetadataValue.json(sorted(missing_pages)),
            "unexpected_pages": dg.MetadataValue.json(sorted(unexpected_pages)),
            "wrong_version": dg.MetadataValue.json(wrong_version),
            "retired_pages": dg.MetadataValue.json(retired),
            "extra_chunks": len(extra),
            "missing_chunks": len(missing),
            "changed_chunks": changed,
        },
    )


@dg.asset
def published_index(candidate_index: Index) -> Index:
    """Only this downstream asset is eligible to replace the served index."""
    return candidate_index
