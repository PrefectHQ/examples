import json
import os
import shutil

import dagster as dg
import pytest

from filings_context import manifest
from filings_context.definitions import defs
from filings_context.defs.assets import (
    filing_chunks,
    published_manifest,
    raw_filings,
    search_index,
)
from filings_context.paths import filings_dir, published_dir, raw_dir


def use_filings(folder, monkeypatch, listed, files=()):
    folder.mkdir()
    (folder / "filings.json").write_text(json.dumps(listed), encoding="utf-8")
    for name, html in files:
        (folder / name).write_text(html, encoding="utf-8")
    monkeypatch.setenv("FILINGS_DIR", str(folder))


def evaluations(result):
    return {e.check_name: e for e in result.get_asset_check_evaluations()}


def test_definitions_load():
    repository = defs().get_repository_def()
    assert repository.has_schedule_def("daily_refresh")
    assert len(repository.asset_graph.asset_check_keys) == 3


def test_build_publishes_a_manifest_that_matches_the_index(build):
    result = build()
    assert result.success
    assert all(check.passed for check in evaluations(result).values())
    unlabeled = evaluations(result)["chunks_have_a_section"].metadata
    assert unlabeled["unlabeled_chunks"].value == 1

    published = manifest.read_manifest()
    assert published["filings"] == 3
    assert published["unlabeled_chunks"] == 1
    assert manifest.sha256(published_dir() / published["index"]) == published["sha256"]


def test_empty_build_is_refused_and_the_last_one_survives(build, tmp_path, monkeypatch):
    build()
    before = manifest.read_manifest()
    use_filings(tmp_path / "empty", monkeypatch, [])
    result = build()
    assert not result.success
    assert not evaluations(result)["build_is_not_empty"].passed
    assert manifest.read_manifest() == before
    assert (published_dir() / before["index"]).exists()

    # Running assets one at a time skips the check, so publishing has its own guard.
    raw_filings()
    filing_chunks()
    search_index()
    with pytest.raises(dg.Failure, match="Refusing to publish"):
        published_manifest()
    assert manifest.read_manifest() == before


def test_publishing_again_does_not_make_old_filings_look_new(build):
    build()
    listing = raw_dir() / "filings.json"
    old = json.loads(listing.read_text("utf-8"))
    old["built_at"] = "2026-01-01T00:00:00+00:00"
    listing.write_text(json.dumps(old), encoding="utf-8")
    for asset in (filing_chunks, search_index, published_manifest):
        asset()
    published = manifest.read_manifest()
    assert published["built_at"] == old["built_at"]
    assert manifest.freshness(published)["manifest_stale"]


def test_one_filing_without_text_is_refused(build, tmp_path, monkeypatch):
    listed = json.loads((filings_dir() / "filings.json").read_text("utf-8"))
    good = (filings_dir() / listed[0]["file"]).read_text("utf-8")
    files = [(listed[0]["file"], good), (listed[1]["file"], "<p>Not found</p>")]
    use_filings(tmp_path / "partial", monkeypatch, listed[:2], files)
    result = build()
    assert not result.success
    check = evaluations(result)["build_is_not_empty"]
    assert check.metadata["filings_without_chunks"].value == ["SAMPLE-TOOLS-2026Q3"]


def test_too_many_unlabeled_chunks_warn_without_blocking(build, tmp_path, monkeypatch):
    listed = json.loads((filings_dir() / "filings.json").read_text("utf-8"))[:1]
    html = "<h3>Item 1. No part before this item</h3><p>" + "Some text. " * 10 + "</p>"
    use_filings(tmp_path / "odd", monkeypatch, listed, [(listed[0]["file"], html)])
    result = build()
    assert result.success
    check = evaluations(result)["chunks_have_a_section"]
    assert not check.passed
    assert check.severity == dg.AssetCheckSeverity.WARN
    assert check.metadata["unlabeled_chunks"].value == 1


@pytest.mark.parametrize(
    ("revenue", "net_income"),
    [
        ("us-gaap:RevenuesNetOfInterestExpense", "us-gaap:NetIncomeLoss"),
        ("us-gaap:Revenues", "us-gaap:ProfitLoss"),
    ],
)
def test_metrics_read_the_tags_real_filers_use(
    build, ask, tmp_path, monkeypatch, revenue, net_income
):
    listed = json.loads((filings_dir() / "filings.json").read_text("utf-8"))[:1]
    html = (filings_dir() / listed[0]["file"]).read_text("utf-8")
    html = html.replace("us-gaap:Revenues", revenue)
    html = html.replace("us-gaap:NetIncomeLoss", net_income)
    use_filings(tmp_path / "tags", monkeypatch, listed, [(listed[0]["file"], html)])
    assert evaluations(build())["filings_have_metrics"].passed
    assert ask("get_metric", metric="quarterly_net_margin")["results"][0]["value"] > 0


def test_a_missing_metric_warns_without_blocking(build, tmp_path, monkeypatch):
    listed = json.loads((filings_dir() / "filings.json").read_text("utf-8"))[:2]
    files = [
        (f["file"], (filings_dir() / f["file"]).read_text("utf-8")) for f in listed
    ]
    files[0] = (files[0][0], files[0][1].replace("us-gaap:NetIncomeLoss", "x:Other"))
    use_filings(tmp_path / "gap", monkeypatch, listed, files)
    result = build()
    assert result.success
    check = evaluations(result)["filings_have_metrics"]
    assert not check.passed
    assert check.severity == dg.AssetCheckSeverity.WARN
    assert check.metadata["missing"].value == [
        f"{listed[0]['ticker']} quarterly_net_margin"
    ]


def test_failed_swap_leaves_the_old_manifest(build, monkeypatch):
    build()
    before = manifest.manifest_path().read_bytes()

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        manifest.write_atomically(manifest.manifest_path(), "{}")
    assert manifest.manifest_path().read_bytes() == before


def test_only_the_current_and_previous_index_are_kept(tmp_path):
    for number in range(4):
        candidate = tmp_path / "candidate"
        candidate.write_text(str(number))
        manifest.publish(candidate, {"source": "test"})
    assert len(list(published_dir().glob("filings-*.duckdb"))) == 2


def test_sample_folder_is_not_modified(build):
    before = {path.name: path.read_bytes() for path in filings_dir().iterdir()}
    build()
    shutil.rmtree(published_dir())
    assert {path.name: path.read_bytes() for path in filings_dir().iterdir()} == before
