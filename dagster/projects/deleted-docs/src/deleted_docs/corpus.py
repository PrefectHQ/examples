"""Unmodified Markdown from dagster-io/dagster PR #32198 (Apache-2.0)."""

import hashlib
import json
from pathlib import Path

BEFORE = "bae286c9f9990d9043b5a6393a78687a15a8f8eb"
AFTER = "7661c4f9ac76f48dd0bbfd917ff3e830149ffbab"
FIXTURE = Path(__file__).with_suffix(".json")


def load_pages(revision: str) -> dict[str, str]:
    """Read a complete snapshot, including pages unchanged by the deletion."""
    data = json.loads(FIXTURE.read_bytes())
    return {
        path: "".join(data["blobs"][blob])
        for path, blob in data["snapshots"][revision].items()
    }


def blob_id(text: str) -> str:
    """Git object ID of the exact UTF-8 bytes, including punctuation and newlines."""
    raw = text.encode("utf-8")
    return hashlib.sha1(
        f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False
    ).hexdigest()


def inventory(revision: str) -> dict[str, str]:
    """Get expected document IDs from the publisher, independently of the importer."""
    return json.loads(FIXTURE.read_bytes())["snapshots"][revision]
