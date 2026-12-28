import asyncio
from pathlib import Path

import dagster as dg
import pytest
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension

from filings_context.defs import assets, checks
from filings_context.server import build_server

QUIET = {"loggers": {"console": {"config": {"log_level": "CRITICAL"}}}}
DEFINITIONS = [
    *dg.load_assets_from_modules([assets]),
    *dg.load_asset_checks_from_modules([checks]),
]


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep every test away from the project's own data folder and settings."""
    for name in ("FILINGS_SOURCE", "FILINGS_DIR", "SEC_USER_AGENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CONTEXT_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


@pytest.fixture
def build():
    def run() -> dg.ExecuteInProcessResult:
        return dg.materialize(DEFINITIONS, run_config=QUIET, raise_on_error=False)

    return run


@pytest.fixture
def ask():
    """Call one tool through a real MCP client connected in memory."""

    def call(tool: str, **arguments) -> dict:
        async def run():
            async with Client(build_server()) as client:
                return (await client.call_tool(tool, arguments)).data

        return asyncio.run(run())

    return call


@pytest.fixture
def with_client():
    """Run an async function against a client that supports skills."""

    def run(use, serve_guide: bool = True):
        async def inner():
            server = build_server(serve_guide)
            async with Client(server, extensions=[SkillsClientExtension()]) as client:
                return await use(client)

        return asyncio.run(inner())

    return run
