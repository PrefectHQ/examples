"""Run 'python rebuild_fixture.py /path/to/dagster' with both commits available."""

import argparse
import json
import subprocess
from pathlib import Path

from src.deleted_docs.corpus import AFTER, BEFORE, FIXTURE

ROOT = "docs/docs/integrations/libraries/dbt/"


def rebuild(repo: Path) -> None:
    """Read Git objects directly so the checkout and line endings cannot affect results."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", repo, *args]).decode("utf-8")

    snapshots = {}
    blobs = {}
    for revision in (BEFORE, AFTER):
        pages = {}
        for entry in git("ls-tree", "-rz", revision, "--", ROOT).split("\0"):
            if not entry.endswith(".md"):
                continue
            metadata, path = entry.split("\t", 1)
            blob = metadata.split()[-1]
            pages[path.removeprefix(ROOT)] = blob
            if blob not in blobs:
                blobs[blob] = git("cat-file", "blob", blob).splitlines(keepends=True)
        snapshots[revision] = pages

    # Keep the fixture readable without adding several thousand lines to the diff.
    rows = [
        f'"{key}": {json.dumps(blobs[key], ensure_ascii=False)}'
        for key in sorted(blobs)
    ]
    manifest = json.dumps(snapshots, indent=2, sort_keys=True)
    FIXTURE.write_text(
        '{"snapshots": ' + manifest + ', "blobs": {\n' + ",\n".join(rows) + "\n}}\n",
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    rebuild(parser.parse_args().repo)
