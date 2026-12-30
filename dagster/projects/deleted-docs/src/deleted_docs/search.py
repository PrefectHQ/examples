"""Small, deterministic lexical search. Only the contents of the index vary."""

import math
import re
from collections import Counter, defaultdict

from deleted_docs.corpus import blob_id

Key = tuple[str, int]  # relative page path, zero-based chunk number
Index = dict[Key, str]  # exact Markdown, not lossy search terms
CHUNK_SIZE = 120
TOP_K = 5
STOP = set(
    "a an and are as before by can do for how i in is it of that the to what which with".split()
)


def words(text: str) -> list[str]:
    return [m.group().lower() for m in WORD.finditer(text)]


WORD = re.compile(r"[A-Za-z0-9]+")
HEADER = re.compile(r"\A---\n.*?\n---\n", re.S)


def build(pages: dict[str, str]) -> Index:
    """Keep the original text, including headings and bytes between search terms."""
    index = {}
    for path, markdown in pages.items():
        header = HEADER.match(markdown)
        start = ordinal = 0
        for i, match in enumerate(
            WORD.finditer(markdown, header.end() if header else 0)
        ):
            if i and i % CHUNK_SIZE == 0:
                index[path, ordinal] = markdown[start : match.start()]
                start = match.start()
                ordinal += 1
        index[path, ordinal] = markdown[start:]
    return index


def versions(index: Index) -> dict[str, str]:
    pieces = defaultdict(list)
    for (path, _), text in sorted(index.items()):
        pieces[path].append(text)
    return {path: blob_id("".join(parts)) for path, parts in pieces.items()}


def update_only(previous: Index, pages: dict[str, str]) -> Index:
    """Rechunk only new or edited pages. Handle deletions during reconciliation."""
    known = versions(previous)
    delta = {p: text for p, text in pages.items() if known.get(p) != blob_id(text)}
    keep = {key: text for key, text in previous.items() if key[0] not in delta}
    return keep | build(delta)


def verified_view(index: Index, expected: dict[str, str]) -> Index:
    """While a repair is pending, withhold only removed and outdated pages."""
    known = versions(index)
    return {k: v for k, v in index.items() if known[k[0]] == expected.get(k[0])}


def search(index: Index, question: str) -> list[Key]:
    """BM25 with positive IDF. Never pad a result list with zero-score chunks."""
    if not index:
        return []
    k1, b = 1.2, 0.75
    terms = {
        key: words(HEADER.sub("", text, count=1) if key[1] == 0 else text)
        for key, text in index.items()
    }
    size = len(terms)
    average = sum(map(len, terms.values())) / size
    if not average:
        return []
    frequency = Counter(word for chunk in terms.values() for word in set(chunk))
    weights = {
        word: math.log1p((size - frequency[word] + 0.5) / (frequency[word] + 0.5))
        for word in sorted(set(words(question)) - STOP)
    }
    scores = {}
    for key, chunk in terms.items():
        counts = Counter(chunk)
        norm = k1 * (1 - b + b * len(chunk) / average)
        score = sum(
            weight * counts[word] * (k1 + 1) / (counts[word] + norm)
            for word, weight in weights.items()
        )
        if score > 0:
            scores[key] = score
    return sorted(scores, key=lambda key: (-scores[key], key))[:TOP_K]
