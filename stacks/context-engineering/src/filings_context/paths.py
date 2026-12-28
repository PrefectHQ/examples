"""Where files live. Dagster writes to these paths and the MCP server reads them."""

import os
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    return Path(os.environ.get("CONTEXT_DATA_DIR") or PROJECT / "data")


def filings_dir() -> Path:
    """Folder with filings.json and the HTML files it lists."""
    return Path(os.environ.get("FILINGS_DIR") or PROJECT / "sample_filings")


def raw_dir() -> Path:
    return data_dir() / "raw"


def chunks_db() -> Path:
    return data_dir() / "build" / "chunks.duckdb"


def candidate_db() -> Path:
    """The finished build before it is published. The server never opens it."""
    return data_dir() / "build" / "candidate.duckdb"


def published_dir() -> Path:
    return data_dir() / "published"
