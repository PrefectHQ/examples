"""Run the Dagster pipeline locally and replay the recorded model replies."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trial_policy.experiment import run, verify

RESULTS = Path(__file__).resolve().parent / "results"


def keyword_vectors(texts):
    """Use two buckets for this fixed question so replay needs no model download."""
    return [[1, 0] if "trial" in text.lower() else [0, 1] for text in texts]


def replay(recording):
    replies = iter(row for row in recording["records"] if row["model_called"])

    def recorded_reply(messages):
        # Only reuse an answer when the entire prompt, including its source, matches.
        row = next(replies, None)
        if row is None or row["messages"] != messages:
            raise ValueError("The request does not match the recorded conversation.")
        return row["answer"], row["completion"]

    with TemporaryDirectory(prefix="trial-policy-") as work:
        result = run(Path(work), chat=recorded_reply, embed=keyword_vectors)
    if next(replies, None) is not None:
        raise ValueError("The replay skipped a recorded reply.")
    return {**result, "mode": "recorded replies", "embedder": "keyword match"}


if __name__ == "__main__":
    recording = json.loads((RESULTS / "trace.json").read_text(encoding="utf-8"))
    print("Local Dagster runs with recorded replies. No model calls.")
    print(recording["question"])
    print("Stage      | Check      | Customer response")
    errors = verify(replay(recording))
    if errors:
        raise SystemExit(f"Replay failed: {errors}")
    print("Verified all five steps. The failed import left the old index in place.")
    print(
        "The app withheld the stale answer until Dagster published the 14-day policy."
    )
    print(
        f"Open the original recording in a browser: {(RESULTS / 'index.html').as_uri()}"
    )
