import json
import os
import shutil
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import dagster as dg
import duckdb

from filings_context import manifest, paths, sec
from filings_context.parse import parse_filing

SCHEMA = """
CREATE TABLE build (built_at VARCHAR, source VARCHAR);
CREATE TABLE filings (
    filing_id VARCHAR PRIMARY KEY, ticker VARCHAR, company VARCHAR,
    form VARCHAR, period_end DATE, source VARCHAR
);
CREATE TABLE chunks (
    chunk_id VARCHAR PRIMARY KEY, filing_id VARCHAR, section VARCHAR,
    heading VARCHAR, body VARCHAR
);
CREATE TABLE facts (
    filing_id VARCHAR, concept VARCHAR, period_start DATE, period_end DATE,
    value DOUBLE, scale INTEGER
);
"""


@dg.asset(kinds={"html"})
def raw_filings() -> dg.MaterializeResult:
    """10-Q filings as HTML, from the sample folder or from SEC EDGAR."""
    use_sec = os.environ.get("FILINGS_SOURCE") == "sec"
    if use_sec:
        try:
            downloaded = sec.download_filings()
        except RuntimeError as error:
            raise dg.Failure(str(error), allow_retries=False) from error
    else:
        folder = paths.filings_dir()
        listed = json.loads((folder / "filings.json").read_text(encoding="utf-8"))
        downloaded = [
            (
                {**filing, "source": f"{folder.name}/{filing['file']}"},
                (folder / filing["file"]).read_bytes(),
            )
            for filing in listed
        ]

    raw = paths.raw_dir()
    shutil.rmtree(raw, ignore_errors=True)
    raw.mkdir(parents=True)
    for filing, html in downloaded:
        (raw / filing["file"]).write_bytes(html)
    origin = "sec.gov" if use_sec else f"local folder {paths.filings_dir().name}"
    listing = {
        # The age of an answer counts from here, when the filings were fetched.
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": origin,
        "filings": [filing for filing, _ in downloaded],
    }
    (raw / "filings.json").write_text(json.dumps(listing, indent=2), encoding="utf-8")
    return dg.MaterializeResult(metadata={"filings": len(downloaded), "source": origin})


@dg.asset(deps=[raw_filings], kinds={"python", "duckdb"})
def filing_chunks() -> dg.MaterializeResult:
    """Text split into chunks, each labeled with its 10-Q section."""
    database = paths.chunks_db()
    database.parent.mkdir(parents=True, exist_ok=True)
    database.unlink(missing_ok=True)
    listing = json.loads((paths.raw_dir() / "filings.json").read_text("utf-8"))
    origin = {key: listing[key] for key in ("built_at", "source")}

    with closing(duckdb.connect(str(database))) as db:
        db.execute(SCHEMA)
        db.execute("INSERT INTO build VALUES ($built_at, $source)", origin)
        for filing in listing["filings"]:
            html = (paths.raw_dir() / filing["file"]).read_text("utf-8", "replace")
            chunks, facts = parse_filing(html)
            db.execute(
                "INSERT INTO filings VALUES ($filing_id, $ticker, $company, $form, "
                "$period_end, $source)",
                {key: value for key, value in filing.items() if key != "file"},
            )
            for number, chunk in enumerate(chunks, start=1):
                db.execute(
                    "INSERT INTO chunks VALUES ($chunk_id, $filing_id, $section, "
                    "$heading, $body)",
                    chunk
                    | {
                        "chunk_id": f"{filing['filing_id']}-{number:03}",
                        "filing_id": filing["filing_id"],
                    },
                )
            for fact in facts:
                db.execute(
                    "INSERT INTO facts VALUES ($filing_id, $concept, $period_start, "
                    "$period_end, $value, $scale)",
                    fact | {"filing_id": filing["filing_id"]},
                )
        [count] = db.execute("SELECT count(*) FROM chunks").fetchone()
    return dg.MaterializeResult(metadata={"chunks": count})


@dg.asset(deps=[filing_chunks], kinds={"duckdb"})
def search_index() -> dg.MaterializeResult:
    """BM25 keyword index over the chunks, plus the governed metrics table."""
    # Work on a copy, because the non-blocking check may still be reading the original.
    shutil.copyfile(paths.chunks_db(), paths.candidate_db())
    with closing(duckdb.connect(str(paths.candidate_db()))) as db:
        # Downloads the extension the first time, then uses the local copy.
        db.execute("INSTALL fts")
        db.execute("LOAD fts")
        db.execute(
            "PRAGMA create_fts_index("
            "'chunks', 'chunk_id', 'heading', 'body', overwrite = 1)"
        )
        db.execute((Path(manifest.__file__).parent / "metrics.sql").read_text("utf-8"))
        [metrics] = db.execute("SELECT count(*) FROM metrics").fetchone()
    return dg.MaterializeResult(metadata={"metric_values": metrics})


@dg.asset(deps=[search_index], kinds={"json"})
def published_manifest() -> dg.MaterializeResult:
    """The file that makes a build live: build time, checksum and counts."""
    with closing(duckdb.connect(str(paths.candidate_db()), read_only=True)) as db:
        [built_at, source] = db.execute("SELECT built_at, source FROM build").fetchone()
        filings, chunks, unlabeled = db.execute(
            "SELECT count(DISTINCT filing_id), count(*), "
            "count(*) FILTER (section IS NULL) FROM chunks"
        ).fetchone()
    if not chunks:
        # The blocking check covers full runs. This covers running this asset alone.
        raise dg.Failure("Refusing to publish an empty index", allow_retries=False)
    published = manifest.publish(
        paths.candidate_db(),
        {
            "built_at": built_at,
            "source": source,
            "filings": filings,
            "chunks": chunks,
            "unlabeled_chunks": unlabeled,
        },
    )
    return dg.MaterializeResult(metadata=published)
