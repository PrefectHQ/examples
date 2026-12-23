from contextlib import closing

import dagster as dg
import duckdb

from filings_context.defs.assets import filing_chunks
from filings_context.paths import chunks_db

UNLABELED_LIMIT = 0.10


@dg.asset_check(asset=filing_chunks, blocking=True)
def build_is_not_empty() -> dg.AssetCheckResult:
    """Stop the run if there are no chunks or if any filing produced none."""
    with closing(duckdb.connect(str(chunks_db()), read_only=True)) as db:
        [chunks] = db.execute("SELECT count(*) FROM chunks").fetchone()
        missing = db.execute(
            "SELECT filing_id FROM filings ANTI JOIN chunks USING (filing_id)"
        ).fetchall()
    return dg.AssetCheckResult(
        passed=chunks > 0 and not missing,
        metadata={
            "chunks": chunks,
            "filings_without_chunks": [filing_id for [filing_id] in missing],
        },
    )


@dg.asset_check(asset=filing_chunks)
def chunks_have_a_section() -> dg.AssetCheckResult:
    """Count chunks with no section label. Warn when they pass 10 percent."""
    with closing(duckdb.connect(str(chunks_db()), read_only=True)) as db:
        chunks, unlabeled = db.execute(
            "SELECT count(*), count(*) FILTER (section IS NULL) FROM chunks"
        ).fetchone()
    return dg.AssetCheckResult(
        passed=unlabeled <= chunks * UNLABELED_LIMIT,
        severity=dg.AssetCheckSeverity.WARN,
        metadata={"unlabeled_chunks": unlabeled, "chunks": chunks},
    )
