"""Run the three offline test suites in the tutorial's locked environment."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
STAGES = ("stage-1-api-key", "stage-2-oauth", "stage-3-authz")


def main() -> int:
    # Each stage has its own analytics_mcp package and seeds its own warehouse.
    for stage in STAGES:
        print(f"Running {stage}", flush=True)
        with TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "tests"],
                cwd=ROOT / stage,
                env={"PATH": os.environ["PATH"], "HOME": tmp, "TMPDIR": tmp},
                check=False,
            )
        if result.returncode:
            message = f"mcp-auth-analytics failed in `{stage}` (pytest exit {result.returncode})."
            print(message, file=sys.stderr)
            if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(summary, "a", encoding="utf-8") as report:
                    print(message, file=report, end="\n\n")
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
