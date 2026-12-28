"""FastMCP server over the published index. It reads files and never writes them."""

import os
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

import duckdb
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.skills.provider import SkillsDirectoryProvider
from pydantic import Field

from filings_context.manifest import freshness, manifest_path, read_manifest, sha256
from filings_context.parse import Section
from filings_context.paths import published_dir

SKILLS = Path(__file__).parent / "skills"

SEARCH = """
SELECT chunk_id, ticker, company, form, period_end, section, heading, body, source
FROM (
    SELECT *, fts_main_chunks.match_bm25(chunk_id, $query) AS score
    FROM chunks JOIN filings USING (filing_id)
    WHERE ($ticker IS NULL OR ticker = upper($ticker))
      AND ($section IS NULL OR section = $section)
)
WHERE score IS NOT NULL
ORDER BY score DESC, chunk_id
LIMIT $limit
"""

METRIC = """
SELECT ticker, company, period_end, value, unit, definition, source
FROM metrics JOIN filings USING (filing_id)
WHERE metric = $metric AND ($ticker IS NULL OR ticker = upper($ticker))
ORDER BY ticker
"""

Ticker = Annotated[str | None, Field(description="Limit to one company, by ticker")]


def answer(sql: str, parameters: dict) -> dict:
    """Run one fixed query and attach the age and origin of what it read."""
    if not manifest_path().exists():
        raise ToolError("Nothing is published yet. Materialize the Dagster assets.")
    manifest = read_manifest()
    index = published_dir() / manifest["index"]
    if not index.exists() or sha256(index) != manifest["sha256"]:
        raise ToolError("The index does not match its manifest. Rebuild it.")
    with closing(duckdb.connect(str(index), read_only=True)) as db:
        db.execute("LOAD fts")
        cursor = db.execute(sql, parameters)
        columns = [column[0] for column in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    return {"results": rows, "context": freshness(manifest)}


def search_filings(
    query: Annotated[str, Field(description="Keywords to find")],
    ticker: Ticker = None,
    section: Annotated[
        Section | None, Field(description="Limit to one 10-Q section")
    ] = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 5,
) -> dict:
    """Search 10-Q text by keyword. Returns the best matching passages first."""
    return answer(
        SEARCH,
        {"query": query, "ticker": ticker, "section": section, "limit": limit},
    )


def get_metric(
    metric: Literal["quarterly_revenue", "quarterly_net_margin"],
    ticker: Ticker = None,
) -> dict:
    """Get a reported financial metric with its unit and definition."""
    return answer(METRIC, {"metric": metric, "ticker": ticker})


def build_server(serve_guide: bool = True) -> FastMCP:
    server = FastMCP(
        "SEC filings",
        providers=[SkillsDirectoryProvider(SKILLS)] if serve_guide else [],
    )
    for tool in (search_filings, get_metric):
        server.tool(tool, annotations={"readOnlyHint": True})
    return server


# SERVE_DATA_GUIDE=0 serves the same tools without the guide, for comparison.
mcp = build_server(serve_guide=os.environ.get("SERVE_DATA_GUIDE", "1") != "0")


def main() -> None:
    mcp.run(show_banner=False)


if __name__ == "__main__":
    main()
