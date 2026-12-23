"""Turn a 10-Q's HTML into labeled text chunks and tagged financial facts."""

import re
from datetime import date
from html.parser import HTMLParser
from typing import Literal, get_args

Section = Literal[
    "cover",
    "financial_statements",
    "mdna",
    "market_risk",
    "controls",
    "legal_proceedings",
    "risk_factors",
    "other_disclosures",
]
SECTIONS = get_args(Section)

# A 10-Q reuses item numbers, so the label depends on the part as well.
LABELS: dict[tuple[str, str], Section] = {
    ("I", "1"): "financial_statements",
    ("I", "2"): "mdna",
    ("I", "3"): "market_risk",
    ("I", "4"): "controls",
    ("II", "1"): "legal_proceedings",
    ("II", "1A"): "risk_factors",
    **{("II", item): "other_disclosures" for item in "23456"},
}

HEADING = re.compile(
    r"^(?:part\s+(?P<part>i{1,2})\b\W*)?(?:item\s+(?P<item>\d+[a-c]?)\b)?",
    re.IGNORECASE,
)
MAX_HEADING = 200
MIN_SECTION = 40  # shorter than this is a table of contents row, not a section
MAX_CHUNK = 1200

BLOCKS = {"p", "div", "tr", "li", "br", "table", "h1", "h2", "h3", "h4", "title"}


class FilingParser(HTMLParser):
    """Collect visible lines of text and the inline XBRL facts among them."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.periods: dict[str, dict] = {}
        self.raw_facts: list[dict] = []
        self._text: list[str] = []
        self._hidden = 0
        self._context: dict = {}
        self._date_field: str | None = None
        self._open_facts: list[dict] = []
        self.feed(html)
        self.close()
        self._flush()

    def _flush(self) -> None:
        if line := " ".join("".join(self._text).split()):
            self.lines.append(line)
        self._text = []

    def handle_starttag(self, tag, attrs) -> None:
        attrs, prefix, name = dict(attrs), *_split(tag)
        if tag in BLOCKS:
            self._flush()
        if tag in ("head", "ix:header"):
            self._hidden += 1
        elif name == "context":
            self._context = self.periods[attrs["id"]] = {"segment": False}
        elif name in ("explicitmember", "typedmember"):
            self._context["segment"] = True
        elif name in ("startdate", "enddate"):
            self._date_field = name
        elif prefix == "ix" and name == "nonfraction":
            self._open_facts.append(attrs | {"text": ""})

    def handle_endtag(self, tag) -> None:
        prefix, name = _split(tag)
        if tag in BLOCKS:
            self._flush()
        elif tag == "td":
            self._text.append(" ")
        elif tag in ("head", "ix:header"):
            self._hidden -= 1
        elif name in ("startdate", "enddate"):
            self._date_field = None
        elif prefix == "ix" and name == "nonfraction" and self._open_facts:
            self.raw_facts.append(self._open_facts.pop())

    def handle_data(self, data) -> None:
        if self._date_field:
            self._context[self._date_field] = data.strip()
        for fact in self._open_facts:
            fact["text"] += data
        if not self._hidden:
            self._text.append(data)


def _split(tag: str) -> tuple[str, str]:
    prefix, _, name = tag.rpartition(":")
    return prefix, name


def parse_filing(html: str) -> tuple[list[dict], list[dict]]:
    """Return (chunks, facts) for one 10-Q."""
    parser = FilingParser(html)
    return _chunks(parser.lines), _facts(parser)


def _chunks(lines: list[str]) -> list[dict]:
    part, section, heading = "", "cover", "Cover page"
    sections: list[tuple[str | None, str, list[str]]] = [(section, heading, [])]
    contents_end = _contents_end(lines)
    for number, line in enumerate(lines):
        part_name, item = _heading(line)
        if number == contents_end:
            # The filing itself starts here. Text before its first heading has no label.
            del sections[1:]
            part = "I"
            sections.append((None, "No item heading", []))
        elif part_name or item:
            part = part_name or part
            sections.append((LABELS.get((part, item)), line, []))
        else:
            sections[-1][2].append(line)

    chunks = []
    for section, heading, body in sections:
        if len(" ".join(body)) < MIN_SECTION:
            continue
        for text in _pack(body):
            chunks.append({"section": section, "heading": heading, "body": text})
    return chunks


def _heading(line: str) -> tuple[str, str]:
    """Return the part and item a line announces, or two empty strings."""
    match = HEADING.match(line)
    if len(line) > MAX_HEADING:
        return "", ""
    return (match["part"] or "").upper(), (match["item"] or "").upper()


def _contents_end(lines: list[str]) -> int | None:
    """Find the last row of the table of contents.

    Item 6 is the last item in a 10-Q. When it shows up twice, the first one closes
    the table of contents. Without this, text that follows the table without a new
    part heading would be labeled as Part II.
    """
    last_items = [n for n, line in enumerate(lines) if _heading(line)[1] == "6"]
    return last_items[0] if len(last_items) > 1 else None


def _pack(lines: list[str]) -> list[str]:
    """Join neighboring lines until the next one would pass MAX_CHUNK."""
    packed = [lines[0]]
    for line in lines[1:]:
        if len(packed[-1]) + len(line) < MAX_CHUNK:
            packed[-1] += "\n" + line
        else:
            packed.append(line)
    return packed


def _facts(parser: FilingParser) -> list[dict]:
    """Keep whole-company amounts that cover a period of time."""
    facts = []
    for raw in parser.raw_facts:
        period = parser.periods.get(raw.get("contextref"), {})
        digits = raw["text"].strip().replace(",", "")
        if period.get("segment", True) or "startdate" not in period:
            continue
        if not re.fullmatch(r"\d+(\.\d+)?", digits):
            continue
        scale = int(raw.get("scale") or 0)
        sign = -1 if raw.get("sign") == "-" else 1
        facts.append(
            {
                "concept": raw["name"],
                "period_start": date.fromisoformat(period["startdate"]),
                "period_end": date.fromisoformat(period["enddate"]),
                "value": sign * float(digits) * 10**scale,
                "scale": scale,
            }
        )
    return facts
