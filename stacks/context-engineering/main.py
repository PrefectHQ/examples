"""Run the whole example in a temporary folder: build it, ask it, break it, fix it."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import dagster as dg
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension

from filings_context.defs import assets, checks
from filings_context.manifest import age_manifest, read_manifest
from filings_context.server import build_server

QUESTION = {"query": "continuing discontinued operations", "ticker": "SAMPLE-TOOLS"}
QUIET = {"loggers": {"console": {"config": {"log_level": "CRITICAL"}}}}


def build() -> dg.ExecuteInProcessResult:
    return dg.materialize(
        [*dg.load_assets_from_modules([assets])]
        + [*dg.load_asset_checks_from_modules([checks])],
        run_config=QUIET,
        raise_on_error=False,
    )


def expect(ok: object, what: str) -> None:
    if not ok:
        raise RuntimeError(f"Expected {what}")


async def ask(client: Client, tool: str, arguments: dict) -> dict:
    return (await client.call_tool(tool, arguments)).data


async def walkthrough(folder: Path) -> None:
    result = await asyncio.to_thread(build)
    expect(result.success, "the first build to succeed")
    first = read_manifest()
    print(
        f"Build         {first['filings']} filings, {first['chunks']} chunks, "
        f"{first['unlabeled_chunks']} without a section label"
    )

    async with Client(build_server(), extensions=[SkillsClientExtension()]) as client:
        rows = (await ask(client, "get_metric", {"metric": "quarterly_net_margin"}))[
            "results"
        ]
        margin = {row["ticker"]: row["value"] for row in rows}
        expect(margin["SAMPLE-TOOLS"] > margin["SAMPLE-BANK"], "the misleading margin")
        print(
            f"Net margin    SAMPLE-TOOLS {margin['SAMPLE-TOOLS']:.0%}, "
            f"SAMPLE-BANK {margin['SAMPLE-BANK']:.0%}"
        )

        [skill] = await client.list_skills()
        guide = await client.read_skill(skill.uri)
        expect(b"SAMPLE-TOOLS" in guide.files["data-traps.md"], "the trap")
        print(f"Data guide    {skill.uri} says to check for a sale")

        answer = await ask(client, "search_filings", QUESTION)
        top = answer["results"][0]
        expect("continuing operations 214" in top["body"], "the split in the filing")
        print(f"Filing text   {top['chunk_id']}: $214M of the $914M is the business")

        age_manifest(48)
        context = (await ask(client, "search_filings", QUESTION))["context"]
        expect(context["manifest_stale"], "a 48-hour-old manifest to be stale")
        print(f"No refresh    stale, {context['manifest_age_hours']} hours old")

        empty = folder / "empty"
        empty.mkdir()
        (empty / "filings.json").write_text("[]")
        os.environ["FILINGS_DIR"] = str(empty)
        aged = read_manifest()
        expect(not (await asyncio.to_thread(build)).success, "an empty build to fail")
        expect(read_manifest() == aged, "the published manifest to survive")
        found = (await ask(client, "search_filings", QUESTION))["results"]
        expect(found, "the published index to keep answering")
        print("Empty build   refused, the last good index still answers")

        del os.environ["FILINGS_DIR"]
        expect(
            (await asyncio.to_thread(build)).success, "the repaired build to succeed"
        )
        context = (await ask(client, "search_filings", QUESTION))["context"]
        expect(not context["manifest_stale"], "a new manifest to be fresh")
        print(f"Rebuild       fresh, {context['manifest_age_hours']} hours old")
        print("\nWhat an agent sees next to every answer:")
        print(json.dumps(context, indent=2))


if __name__ == "__main__":
    for name in ("FILINGS_SOURCE", "FILINGS_DIR"):
        os.environ.pop(name, None)
    with TemporaryDirectory() as temporary:
        os.environ["CONTEXT_DATA_DIR"] = str(Path(temporary) / "data")
        asyncio.run(walkthrough(Path(temporary)))
