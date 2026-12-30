"""Test the main functionality of the internal tools."""

import sys
from functools import partial
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from .. import catalog, run_example, runner
from ..__main__ import main
from ..utils import EXAMPLES_ROOT, ExampleType, get_examples, parse_frontmatter
from .test_catalog import FOLDER_MANIFEST, folder_example


@pytest.fixture
def cli(monkeypatch):
    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["internal", *args])
        return main()

    return invoke


def test_both_list_commands_show_each_maintained_project_once(cli, capsys):
    assert cli("run-example", "-l") == 0
    listing = capsys.readouterr().out
    assert cli("list") == 0
    assert capsys.readouterr().out == listing

    projects = [e for e in catalog.discover().examples if e.meta.status == "maintained"]
    rows = [
        line
        for line in listing.splitlines()
        if " [" in line and not line.startswith(" ")
    ]
    assert [row.split()[0] for row in rows] == [e.slug for e in projects]
    for row, project in zip(rows, projects, strict=True):
        assert row.endswith(project.path)
        assert (EXAMPLES_ROOT / project.path).exists()
        assert project.meta.description in listing
    for path in listing.split("Legacy scripts:\n")[1].splitlines():
        assert (EXAMPLES_ROOT / path).is_file()


@pytest.mark.parametrize("exit_code", [0, 7])
def test_project_uses_runner_and_reports_failures(cli, monkeypatch, capsys, exit_code):
    calls = []

    def run(argv, *, cwd, **kwargs):
        calls.append((argv, cwd))
        return exit_code

    monkeypatch.setattr(runner, "run_example", partial(runner.run_example, run=run))
    status = cli("run-example", "-e", "airflow-cutover")
    assert calls == [
        (
            ["uv", "run", "--project", ".", "--locked", "python", "test_cutover.py"],
            EXAMPLES_ROOT / "dagster/integrations/airflow-cutover",
        )
    ]
    assert status == (1 if exit_code else 0)
    assert ("failed exit code 7" if exit_code else "passed") in capsys.readouterr().out


def test_manual_and_missing_secret_projects_do_not_launch(
    cli, monkeypatch, tmp_path, capsys
):
    folder_example(tmp_path, "fastmcp/weather")
    manual = FOLDER_MANIFEST.replace("test: import-only", "test: skip")
    folder_example(tmp_path, "fastmcp/manual", manual)
    monkeypatch.setattr(catalog, "discover", partial(catalog.discover, tmp_path))
    monkeypatch.setattr(
        runner, "run_example", partial(runner.run_example, run=pytest.fail)
    )
    monkeypatch.delenv("WEATHER_API_KEY", raising=False)
    assert cli("list") == 0
    listing = capsys.readouterr().out
    assert "manual [manual setup" in listing
    assert "weather [import only, requires WEATHER_API_KEY]" in listing
    assert cli("run-example", "-e", "fastmcp/manual") != 0
    error = capsys.readouterr().err
    assert "skipped" in error and "fastmcp/manual/README.md" in error
    assert cli("run-example", "-e", "weather") != 0
    assert "missing secrets: WEATHER_API_KEY" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name",
    [
        "01_getting_started/01_hello_world.py",
        "examples/archive/04_retries.py",
        "04_retries",
    ],
)
def test_legacy_scripts_use_the_discovered_file(cli, monkeypatch, name):
    def run(argv, **kwargs):
        path = Path(argv[1])
        assert path.is_file()
        assert path.stem == Path(name).stem
        return CompletedProcess(argv, 0)

    monkeypatch.setattr(run_example.subprocess, "run", run)
    assert cli("run-example", "-e", name) == 0


def test_missing_example_suggests_current_list(cli, capsys):
    assert cli("run-example", "-e", "retired-project") != 0
    assert "python -m internal run-example -l" in capsys.readouterr().err


def test_get_examples():
    """Test that we can find examples in the repository."""
    examples = list(get_examples())
    assert len(examples) > 0

    # Check that we have the hello world example
    hello_world_examples = [
        e for e in examples if "01_getting_started/01_hello_world.py" in e.repo_filename
    ]
    assert len(hello_world_examples) > 0, "Hello world example not found"

    # Check that the example is configured correctly
    hello_world = hello_world_examples[0]
    assert hello_world.type == ExampleType.MODULE
    assert "hello_world.py" in hello_world.filename
    assert hello_world.metadata is not None
    assert hello_world.cli_args is not None
    assert hello_world.cli_args[0] in ["prefect", "python"]
    assert hello_world.stem == "01_hello_world"


def test_parse_frontmatter():
    """Test that we can parse frontmatter from example files."""
    example_content = """---
deploy: true
tags:
  - flows
  - getting-started
---

import prefect
from prefect import flow

@flow
def hello():
    print("Hello, World!")

if __name__ == "__main__":
    hello()
"""
    frontmatter, code = parse_frontmatter(example_content)
    assert frontmatter is not None
    assert frontmatter.get("deploy") is True
    assert "tags" in frontmatter
    assert "flows" in frontmatter["tags"]
    assert "getting-started" in frontmatter["tags"]
    assert "import prefect" in code
    assert "@flow" in code
