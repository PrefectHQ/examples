import json

import pytest

from filings_context.parse import _pack, parse_filing
from filings_context.paths import filings_dir


def sections(html: str) -> list[str | None]:
    return [chunk["section"] for chunk in parse_filing(html)[0]]


def body(text: str) -> str:
    return f"<p>{text} {'More words fill out this paragraph. ' * 3}</p>"


def test_label_depends_on_the_part_as_well_as_the_item():
    html = (
        f"<h2>Part I</h2><h3>Item 1. Financial Statements</h3>{body('Statements.')}"
        f"<h2>PART II</h2><h3>ITEM 1. LEGAL PROCEEDINGS</h3>{body('Lawsuits.')}"
        f"<h3>Item 1A. Risk Factors</h3>{body('Risks.')}"
    )
    assert sections(html) == [
        "financial_statements",
        "legal_proceedings",
        "risk_factors",
    ]


def test_part_and_item_on_one_line_with_nonbreaking_spaces():
    html = f"<p>Part&#160;I, Item&#160;2.&#160;Management’s Discussion</p>{body('x')}"
    assert sections(html) == ["mdna"]


def test_unknown_item_is_kept_without_a_label():
    html = f"<h2>Part I</h2><h3>Item 9. Something new</h3>{body('Text.')}"
    assert sections(html) == [None]


def test_table_of_contents_makes_no_chunks():
    html = (
        "<table><tr><td>Part I.</td><td>Financial Information</td></tr>"
        "<tr><td>Item 2.</td><td>Management’s Discussion</td><td>3</td></tr></table>"
    )
    assert parse_filing(html)[0] == []


CONTENTS = "".join(
    f"<p>{row}</p>"
    for row in (
        "Part I. Financial Information",
        "Item 1. Financial Statements",
        "Item 2. Management’s Discussion",
        "Part II. Other Information",
        "Item 1. Legal Proceedings",
        "Item 6. Exhibits",
    )
)


def test_first_heading_after_the_contents_belongs_to_part_one():
    # Bank of America's MD&A follows the table of contents with no "Part I" line.
    html = (
        f"{CONTENTS}<h3>Item 2. Management’s Discussion</h3>{body('Review.')}"
        f"<h2>Part II</h2><h3>Item 6. Exhibits</h3>{body('List.')}"
    )
    assert sections(html) == ["mdna", "other_disclosures"]


def test_text_without_item_headings_has_no_label():
    # JPMorgan's review and statements have no item headings at all.
    html = (
        f"{CONTENTS}{body('Credit conditions.')}"
        f"<h3>Item 4. Controls and Procedures</h3>{body('Effective.')}"
        f"<h2>Part II</h2><h3>Item 6. Exhibits</h3>{body('List.')}"
    )
    assert sections(html) == [None, "controls", "other_disclosures"]


def test_long_sections_are_split_between_lines():
    lines = [character * 500 for character in "abcde"]
    packed = _pack(lines)
    assert [len(chunk) for chunk in packed] == [1001, 1001, 500]
    assert "\n".join(packed).split("\n") == lines


def test_facts_skip_segments_and_keep_the_sign():
    html = (filings_dir() / "sample-foods-10q.html").read_text("utf-8")
    _, facts = parse_filing(html)
    values = {(f["concept"], f["period_start"].month): f["value"] for f in facts}
    assert values == {
        ("us-gaap:Revenues", 7): 860e6,
        ("us-gaap:Revenues", 1): 2525e6,
        ("us-gaap:NetIncomeLoss", 7): -12e6,
        ("us-gaap:NetIncomeLoss", 1): 71e6,
    }


@pytest.mark.parametrize("name", ["bank", "tools", "foods"])
def test_sample_filings_say_they_are_synthetic(name):
    html = (filings_dir() / f"sample-{name}-10q.html").read_text("utf-8")
    cover = parse_filing(html)[0][0]
    assert cover["section"] == "cover"
    assert "SYNTHETIC SAMPLE" in cover["body"]
    listed = json.loads((filings_dir() / "filings.json").read_text("utf-8"))
    assert all("synthetic" in filing["company"] for filing in listed)
