"""Publish a build and describe it in one small file the server reads first."""

import argparse
import hashlib
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from filings_context.paths import published_dir

STALE_AFTER_HOURS = 36  # one daily refresh plus half a day of slack


def manifest_path() -> Path:
    return published_dir() / "manifest.json"


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def write_atomically(path: Path, text: str) -> None:
    """Write a temporary file next to `path`, then swap it in with one rename.

    A reader sees the old file or the new one, never half of either.
    """
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def publish(candidate: Path, details: dict) -> dict:
    """Copy the build under a new name, then point the manifest at it."""
    folder = published_dir()
    folder.mkdir(parents=True, exist_ok=True)
    checksum = sha256(candidate)
    index = folder / f"filings-{checksum[:12]}.duckdb"
    shutil.copyfile(candidate, index)

    previous = read_manifest()["index"] if manifest_path().exists() else None
    manifest = {**details, "index": index.name, "sha256": checksum}
    write_atomically(manifest_path(), json.dumps(manifest, indent=2) + "\n")

    # Keep the previous index in case a request is still reading it.
    for old in folder.glob("filings-*.duckdb"):
        if old.name not in (index.name, previous):
            old.unlink()
    return manifest


def read_manifest() -> dict:
    return json.loads(manifest_path().read_text(encoding="utf-8"))


def freshness(manifest: dict) -> dict:
    """The provenance block that goes into every answer."""
    age = datetime.now(UTC) - datetime.fromisoformat(manifest["built_at"])
    hours = age / timedelta(hours=1)
    return {
        "built_at": manifest["built_at"],
        "manifest_age_hours": round(hours, 1),
        "manifest_stale": hours > STALE_AFTER_HOURS,
        "source": manifest["source"],
        "index_sha256": manifest["sha256"],
    }


def age_manifest(hours: float) -> dict:
    """Backdate the manifest, as if the pipeline had not run for `hours`."""
    manifest = read_manifest()
    built_at = datetime.now(UTC) - timedelta(hours=hours)
    manifest["built_at"] = built_at.isoformat(timespec="seconds")
    write_atomically(manifest_path(), json.dumps(manifest, indent=2) + "\n")
    return manifest


def age_main() -> None:
    parser = argparse.ArgumentParser(description=age_manifest.__doc__)
    parser.add_argument("hours", type=float)
    manifest = age_manifest(parser.parse_args().hours)
    print(f"{manifest_path()} now says it was built at {manifest['built_at']}")
