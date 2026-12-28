import pytest
from fastmcp.exceptions import ToolError

from filings_context import manifest
from filings_context.paths import published_dir

QUESTION = {"query": "credit funding conditions", "ticker": "SAMPLE-BANK"}


def test_a_business_sale_inflates_net_margin(build, ask):
    build()
    rows = ask("get_metric", metric="quarterly_net_margin")["results"]
    margin = {row["ticker"]: row["value"] for row in rows}
    # The metric ranks them one way and the continuing business the other.
    assert margin["SAMPLE-TOOLS"] == 0.4271 > margin["SAMPLE-BANK"] == 0.25
    assert 214 / 2140 < margin["SAMPLE-BANK"]

    # Nothing in the answer hints at it. The filing text has the split.
    assert "continu" not in " ".join(row["definition"] for row in rows)
    split = {"query": "continuing discontinued operations"}
    top = ask("search_filings", **split, ticker="SAMPLE-TOOLS")["results"][0]
    assert "Income from continuing operations 214" in top["body"]


def test_section_filter_hides_text_that_is_there(build, ask):
    build()
    assert ask("search_filings", **QUESTION, section="mdna")["results"] == []

    top = ask("search_filings", **QUESTION)["results"][0]
    assert top["ticker"] == "SAMPLE-BANK"
    assert top["section"] == "financial_statements"
    assert "Funding conditions were stable" in top["body"]

    # The filter itself works. It finds companies that use Part I, Item 2.
    other = QUESTION | {"ticker": "sample-tools"}
    assert ask("search_filings", **other, section="mdna")["results"]


def test_metrics_use_the_quarter_and_carry_their_definition(build, ask):
    build()
    answer = ask("get_metric", metric="quarterly_revenue")
    values = {row["ticker"]: row["value"] for row in answer["results"]}
    assert values == {
        "SAMPLE-BANK": 1200e6,
        "SAMPLE-FOODS": 860e6,
        "SAMPLE-TOOLS": 2140e6,  # not the rounded 2.1 billion from the text
    }
    assert "three months" in answer["results"][0]["definition"]

    margin = ask("get_metric", metric="quarterly_net_margin", ticker="SAMPLE-FOODS")
    assert margin["results"][0]["value"] == -0.014


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("search_filings", QUESTION),
        ("search_filings", QUESTION | {"section": "mdna"}),  # no results
        ("get_metric", {"metric": "quarterly_revenue"}),
    ],
)
def test_every_answer_reports_age(build, ask, tool, arguments):
    build()
    context = ask(tool, **arguments)["context"]
    assert context["manifest_stale"] is False
    assert context["manifest_age_hours"] < 1
    assert context["source"] == "local folder sample_filings"

    manifest.age_manifest(35)
    assert ask(tool, **arguments)["context"]["manifest_stale"] is False
    manifest.age_manifest(37)
    context = ask(tool, **arguments)["context"]
    assert context["manifest_stale"] is True
    assert context["manifest_age_hours"] == 37

    build()
    assert ask(tool, **arguments)["context"]["manifest_stale"] is False


def test_missing_or_altered_index_is_an_error(build, ask):
    with pytest.raises(ToolError, match="Nothing is published"):
        ask("search_filings", **QUESTION)
    build()
    index = published_dir() / manifest.read_manifest()["index"]
    index.write_bytes(index.read_bytes() + b"x")
    with pytest.raises(ToolError, match="does not match its manifest"):
        ask("search_filings", **QUESTION)


def test_guide_is_served_and_documents_the_trap(with_client):
    async def read(client):
        [entry] = await client.list_skills()
        skill = await client.read_skill(entry.uri)
        [trap] = await client.read_resource("skill://data-guide/data-traps.md")
        return entry.uri, sorted(skill.files), trap.text

    uri, files, trap = with_client(read)
    assert uri == "skill://data-guide/SKILL.md"
    assert files == ["SKILL.md", "data-traps.md"]
    assert 'section="mdna"' in trap and "SAMPLE-BANK" in trap
    assert "continuing operations" in trap and "SAMPLE-TOOLS" in trap


def test_guide_can_be_turned_off(with_client):
    async def read(client):
        return await client.list_resources(), await client.list_tools()

    resources, tools = with_client(read, serve_guide=False)
    assert resources == []
    # Without the guide, nothing in the tool list gives the trap away.
    listed = " ".join(tool.model_dump_json() for tool in tools)
    for hint in ("Item 1", "data-guide", "continuing operations"):
        assert hint not in listed
