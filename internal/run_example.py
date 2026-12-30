from __future__ import annotations

import os
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .utils import EXAMPLES_ROOT, ExampleType, get_examples
from .utils import Example as LegacyScript

if TYPE_CHECKING:
    from .catalog import Example

MINUTES = 60
TIMEOUT = 10 * MINUTES  # 10 minutes timeout for running examples
MODES = {"run": "run", "import-only": "import only", "skip": "manual setup"}


def run_script(example: LegacyScript) -> int:
    """Run a single example script and return its exit code."""
    t0 = time.time()

    # Archived scripts still name their old folders in frontmatter. Use the
    # discovered file for self-invocations and preserve custom commands.
    if not example.cli_args:
        print(f"No command configured for {example.repo_filename}", file=sys.stderr)
        return 1
    cli_args = list(example.cli_args)
    if (
        len(cli_args) >= 2
        and cli_args[0] in ("python", "python3")
        and Path(cli_args[1]).name == Path(example.filename).name
    ):
        cli_args[:2] = [sys.executable, example.filename]

    print(f"Running: {_script_path(example)}", flush=True)

    try:
        process = subprocess.run(
            cli_args,
            check=False,
            env=os.environ | (example.env or {}),
            timeout=TIMEOUT,
        )
        total_time = time.time() - t0

        if process.returncode == 0:
            print(f"Success after {total_time:.2f}s ✅")
        else:
            print(
                f"Failed after {total_time:.2f}s with return code {process.returncode} ❌"
            )
        return process.returncode
    except subprocess.TimeoutExpired:
        total_time = time.time() - t0
        print(f"Timed out after {total_time:.2f}s ⏱️")
        return 1
    except OSError as e:
        total_time = time.time() - t0
        print(f"Failed after {total_time:.2f}s with exception: {e} ❌")
        return 1


def _projects() -> list[Example] | None:
    # Import lazily: internal.__init__ also exposes these helpers when
    # running python -m internal.catalog or python -m internal.runner.
    from .catalog import discover
    from .runner import select

    found = discover()
    if found.errors:
        print(
            "Invalid example metadata. Run `python -m internal.catalog --check`.",
            file=sys.stderr,
        )
        for error in found.errors:
            print(f"  - {error}", file=sys.stderr)
        return None
    projects, _ = select(found.examples, run_all=True)
    return projects


def _legacy_scripts() -> list[LegacyScript]:
    return [e for e in get_examples() if e.type == ExampleType.MODULE and e.cli_args]


def _script_path(example: LegacyScript) -> str:
    return Path(example.filename).relative_to(EXAMPLES_ROOT).as_posix()


def list_examples() -> int:
    """List maintained projects and the paths of older Python scripts."""
    projects = _projects()
    if projects is None:
        return 2

    print(f"Maintained projects ({len(projects)}) · Use uv to run these projects")
    for project in projects:
        meta = project.meta
        mode = MODES[meta.test]
        if meta.requires_secrets:
            mode += f", requires {', '.join(meta.requires_secrets)}"
        print(f"{project.slug} [{mode}]  {project.path}")
        print(f"  {meta.description}")

    scripts = _legacy_scripts()
    if scripts:
        print("\nLegacy scripts:")
        for script in scripts:
            print(_script_path(script))
    return 0


def run_single_example(example_name_or_path: str) -> int:
    """Resolve maintained projects first, then legacy script paths and names."""
    from .runner import run_example

    name = example_name_or_path.removeprefix("./").rstrip("/")
    projects = _projects()
    if projects is None:
        return 2
    for project in projects:
        if name in (project.slug, project.path):
            setup = (
                f"{project.path}/README.md"
                if project.kind == "folder"
                else project.path
            )
            print(f"Requires uv. Check {setup} for project prerequisites.", flush=True)
            result = run_example(project)
            if result.outcome == "skipped":
                print(
                    f"{name} skipped ({result.reason}). See {setup} for manual setup.",
                    file=sys.stderr,
                )
                return 1
            return 0 if result.ok else 1

    scripts = _legacy_scripts()
    matches = [e for e in scripts if name in (e.repo_filename, _script_path(e))]
    if not matches:
        matches = [e for e in scripts if name == e.stem]
    if not matches and name and "/" not in name:
        matches = [e for e in scripts if name in e.repo_filename]

    if not matches:
        print(
            f"No example found for {example_name_or_path!r}. It may have moved or been retired. "
            "Run `python -m internal run-example -l` for current names and paths.",
            file=sys.stderr,
        )
        return 1

    if len(matches) > 1:
        print(
            f"Multiple examples found matching {name!r}. Choose a path:",
            file=sys.stderr,
        )
        for script in matches:
            print(f"- {_script_path(script)}", file=sys.stderr)
        return 1

    return run_script(matches[0])


def run_random_example():
    """Preserve the legacy random-script command."""
    examples = _legacy_scripts()

    if not examples:
        print("No examples found.")
        return 1

    example = random.choice(examples)
    return run_script(example)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m internal.run_example <example_name_or_path>")
        sys.exit(1)

    example_name_or_path = sys.argv[1]
    sys.exit(run_single_example(example_name_or_path))
