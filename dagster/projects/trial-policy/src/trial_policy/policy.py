"""The support application reads a single published snapshot per request."""

import hashlib
import json
import math
import re
from pathlib import Path

from trial_policy.models import QUESTION, SYSTEM

TRIAL = "trial.md"
HANDOFF = "I need to confirm the current trial length with support before I give you a number."


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(root: Path) -> dict:
    data = (root / "help.json").read_bytes()
    return {**json.loads(data), "sha256": digest(data)}


def duration(text):
    matches = re.findall(r"\b(\d+)[ -]days?\b", text, flags=re.IGNORECASE)
    return int(matches[0]) if len(matches) == 1 else None


def trial_length(days):
    return "1 day" if days == 1 else f"{days} days"


def extract(source, broken):
    docs = {}
    for name, text in source["docs"].items():
        # Simulate a parser that drops every paragraph after the first.
        extracted = text.partition("\n\n")[0] if broken else text
        docs[name] = " ".join(extracted.split())
    return docs


def valid(source, docs):
    expected = duration(source["docs"][TRIAL])
    return (
        expected is not None
        and duration(docs.get(TRIAL, "")) == expected
        and docs == extract(source, broken=False)
    )


def cosine(u, v):
    scale = math.hypot(*u) * math.hypot(*v)
    return sum(a * b for a, b in zip(u, v, strict=True)) / scale if scale else 0.0


def keyword_vectors(texts):
    """Count the three help topics locally instead of downloading an embedding model."""
    topics = ("trial", "refund", "invitation")
    return [[text.lower().count(topic) for topic in topics] for text in texts]


def prompt(label, passage):
    return [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": f"Source [{label}]\n{passage}\n\nQuestion: {QUESTION}",
        },
    ]


def support(root, guarded, embed, chat):
    data = (root / "index.json").read_bytes()
    index = json.loads(data)
    source = snapshot(root)
    info = {
        "source_version": source["version"],
        "source_sha256": source["sha256"],
        "source_days": duration(source["docs"][TRIAL]),
        "index_version": index["version"],
        "index_source_sha256": index["source_sha256"],
        "index_days": duration(index["docs"][TRIAL]),
        "index_sha256": digest(data),
        "guard_enabled": guarded,
    }
    if guarded and source["sha256"] != index["source_sha256"]:
        return dict(
            info,
            model_called=False,
            answer=HANDOFF,
            passage=None,
            citation=None,
            scores={},
            messages=[],
        )

    (query,) = embed([QUESTION])
    scores = {name: cosine(query, vec) for name, vec in index["vectors"].items()}
    top = max(scores, key=scores.get)
    label = f"{top}@{index['version']}"
    passage = index["docs"][top]
    info.update(passage=passage, citation=label, scores=scores)
    if chat is None:
        # Read the retrieved copy, even if the help center has a newer answer.
        days = duration(passage)
        answer = f"{trial_length(days)} [{label}]" if days is not None else HANDOFF
        return dict(info, model_called=False, answer=answer, messages=[])

    messages = prompt(label, passage)
    answer, completion = chat(messages)
    return dict(
        info,
        model_called=True,
        answer=answer,
        messages=messages,
        completion=completion,
    )
