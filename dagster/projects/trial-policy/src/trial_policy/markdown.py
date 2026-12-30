"""Replay the old and current versions of a single Markdown trial policy."""

import json
import re
from pathlib import Path

from trial_policy.components.policy_index_component import make_definitions
from trial_policy.experiment import refresh
from trial_policy.policy import TRIAL, duration, keyword_vectors, policy_days, snapshot

# Narrow on purpose. A number from a refund window is not a trial length.
_TRIAL_LINE = re.compile(
    r"(?:the |your |our )?(?:free )?trial(?: period| length)?(?: lasts| is|:)"
    r" [1-9][0-9]{0,3} days?\.?",
    re.IGNORECASE,
)


def read_policy(path: Path) -> str:
    if path.suffix.lower() not in {".md", ".markdown"} or not path.is_file():
        raise ValueError(f"Expected a Markdown file: {path}")
    try:
        # Keep line endings intact so a content edit changes the fingerprint.
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Expected UTF-8 Markdown: {path}") from exc
    except OSError as exc:
        raise ValueError(f"Cannot read {path}: {exc.strerror}") from exc


def clear_trial_length(text: str) -> bool:
    """Only accept a dedicated trial line. Decline mixed rules and code samples."""
    if any(marker in text for marker in ("```", "~~~", "<!--")):
        return False
    found = False
    for line in text.splitlines():
        if _TRIAL_LINE.fullmatch(line.rstrip()):
            if found:
                return False
            found = True
            continue
        if re.search(
            r"\b(?:minutes?|hours?|days?|weeks?|months?|years?)\b", line, re.IGNORECASE
        ):
            return False
        # Accept a title such as "# Free trial", but decline additional rules.
        if re.search(r"\btrials?\b", line, re.IGNORECASE) and (
            not line.startswith("#")
            or re.search(r"\b(?:no|not|never|expired|ended)\b|\d", line, re.IGNORECASE)
        ):
            return False
    return found


def compare_policies(root: Path, indexed: str, current: str):
    """Report the published value and the guarded answer using a temporary index."""
    definitions = make_definitions(
        root, keyword_vectors, trial_check=clear_trial_length
    )
    index_path = root / "index.json"

    def replace_source(text, version):
        (root / "help.json").write_text(
            json.dumps({"version": version, "docs": {TRIAL: text}}), encoding="utf-8"
        )

    def publish():
        status = refresh(definitions)
        if status["check"] == "Failed":
            return "Blocked"
        if not status["run_success"] or "search_index" not in status["materialized"]:
            raise RuntimeError("The check passed but the index did not publish.")
        return "Passed"

    def row(step, check):
        if not index_path.exists():
            return step, None, None, check
        index = json.loads(index_path.read_bytes())
        published = duration(index["docs"][TRIAL])
        answer = policy_days(snapshot(root), index, TRIAL, per_page=True)
        return step, published, answer, check

    replace_source(indexed, "indexed")
    first = publish()
    if indexed == current:
        return [row("Unchanged", first)]

    replace_source(current, "current")
    before = row(
        "Before refresh", "Pending" if first == "Passed" else "Old copy blocked"
    )
    return [before, row("After refresh", publish())]
