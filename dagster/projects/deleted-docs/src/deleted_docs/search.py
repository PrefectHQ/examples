"""Small, deterministic lexical search. Only the contents of the index vary."""

import math
import re
from collections import Counter

Key = tuple[str, int]  # relative page path, zero-based chunk number
Index = dict[Key, list[str]]
CHUNK_SIZE = 120
TOP_K = 5
STOP = set(
    "a an and are as before by can do for how i in is it of that the to what which with".split()
)


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def build(pages: dict[str, str]) -> Index:
    index = {}
    for path, markdown in pages.items():
        body = re.sub(r"\A---\n.*?\n---\n", "", markdown, count=1, flags=re.S)
        tokens = words(body)
        for start in range(0, len(tokens), CHUNK_SIZE):
            index[path, start // CHUNK_SIZE] = tokens[start : start + CHUNK_SIZE]
    return index


def update_only(previous: Index, pages: dict[str, str]) -> Index:
    """Replace each incoming page in full, even when it got shorter.

    This common incremental update has no instructions for missing pages.
    """
    untouched = {key: value for key, value in previous.items() if key[0] not in pages}
    return untouched | build(pages)


def search(index: Index, question: str) -> list[Key]:
    """BM25 with positive IDF. Never pad a result list with zero-score chunks."""
    if not index:
        return []
    k1, b = 1.2, 0.75
    size = len(index)
    average = sum(map(len, index.values())) / size
    frequency = Counter(word for chunk in index.values() for word in set(chunk))
    weights = {
        word: math.log1p((size - frequency[word] + 0.5) / (frequency[word] + 0.5))
        for word in sorted(set(words(question)) - STOP)
    }
    scores = {}
    for key, chunk in index.items():
        counts = Counter(chunk)
        norm = k1 * (1 - b + b * len(chunk) / average)
        score = sum(
            weight * counts[word] * (k1 + 1) / (counts[word] + norm)
            for word, weight in weights.items()
        )
        if score > 0:
            scores[key] = score
    return sorted(scores, key=lambda key: (-scores[key], key))[:TOP_K]
