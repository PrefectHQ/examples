"""The download code against canned responses. Nothing here contacts sec.gov."""

import json

import pytest

from filings_context import sec
from filings_context.manifest import read_manifest
from filings_context.paths import filings_dir

CONTACT = "Test Suite tests@example.com"


@pytest.fixture
def requests(monkeypatch):
    """Serve the synthetic sample for every document and record each URL."""
    urls = []
    tickers = {f"CIK{cik:010}": ticker for ticker, cik in sec.COMPANIES.items()}

    def get(url: str) -> bytes:
        urls.append(url)
        if "/submissions/" in url:
            ticker = tickers[url.rsplit("/", 1)[1].removesuffix(".json")]
            recent = {
                "form": ["424B2", "10-Q", "10-Q"],
                "reportDate": ["", sec.PERIOD, "2026-06-30"],
                "accessionNumber": ["1-1-1", f"{ticker}-26-2", "1-1-3"],
                "primaryDocument": ["a.htm", "report.htm", "c.htm"],
            }
            company = {"name": ticker, "tickers": [ticker]}
            return json.dumps(company | {"filings": {"recent": recent}}).encode()
        return (filings_dir() / "sample-tools-10q.html").read_bytes()

    monkeypatch.setattr(sec, "get", get)
    return urls


@pytest.mark.parametrize("value", [None, "", "Mozilla/5.0"])
def test_no_contact_means_no_request(build, requests, monkeypatch, value):
    monkeypatch.setenv("FILINGS_SOURCE", "sec")
    if value is not None:
        monkeypatch.setenv("SEC_USER_AGENT", value)
    with pytest.raises(RuntimeError, match="Set SEC_USER_AGENT"):
        sec.download_filings()
    result = build()
    assert not result.success
    [failure] = result.filter_events(lambda event: event.is_step_failure)
    assert (
        "Set SEC_USER_AGENT" in failure.step_failure_data.user_failure_data.description
    )
    assert requests == []


def test_download_picks_the_right_quarter(build, ask, requests, monkeypatch):
    monkeypatch.setenv("FILINGS_SOURCE", "sec")
    monkeypatch.setenv("SEC_USER_AGENT", CONTACT)
    assert build().success
    assert requests[:2] == [
        "https://data.sec.gov/submissions/CIK0000019617.json",
        "https://www.sec.gov/Archives/edgar/data/19617/JPM262/report.htm",
    ]
    assert read_manifest()["source"] == "sec.gov"
    rows = ask("get_metric", metric="quarterly_revenue", ticker="JPM")["results"]
    assert rows[0]["source"] == requests[1]


def test_wrong_company_is_an_error(requests, monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", CONTACT)
    monkeypatch.setattr(sec, "COMPANIES", {"NOPE": sec.COMPANIES["JPM"]})
    with pytest.raises(RuntimeError, match="expected NOPE"):
        sec.download_filings()
