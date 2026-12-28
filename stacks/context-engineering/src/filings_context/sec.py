"""Download one quarter of 10-Qs from SEC EDGAR. Runs only when FILINGS_SOURCE=sec."""

import json
import os
import time
import urllib.request

PERIOD = "2026-09-30"
COMPANIES = {"JPM": 19617, "BAC": 70858, "CAT": 18230}  # ticker: CIK

SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010}.json"
DOCUMENT = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{name}"


def user_agent() -> str:
    """SEC blocks anonymous clients, so refuse to send a request without a contact."""
    value = os.environ.get("SEC_USER_AGENT", "").strip()
    if "@" not in value:
        raise RuntimeError(
            "Set SEC_USER_AGENT to your name and a contact email before downloading "
            "from sec.gov. SEC requires it: "
            "https://www.sec.gov/os/accessing-edgar-data"
        )
    return value


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent()})
    time.sleep(0.2)  # SEC allows 10 requests per second. Stay well under it.
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def download_filings() -> list[tuple[dict, bytes]]:
    """Return (filing, html) for each company's 10-Q covering PERIOD."""
    user_agent()
    filings = []
    for ticker, cik in COMPANIES.items():
        company = json.loads(get(SUBMISSIONS.format(cik=cik)))
        if ticker not in company["tickers"]:
            raise RuntimeError(f"CIK {cik} is {company['name']}, expected {ticker}")
        recent = company["filings"]["recent"]
        matches = [
            i
            for i, form in enumerate(recent["form"])
            if form == "10-Q" and recent["reportDate"][i] == PERIOD
        ]
        if not matches:
            raise RuntimeError(f"No 10-Q for {ticker} with report date {PERIOD}")
        accession = recent["accessionNumber"][matches[0]]
        url = DOCUMENT.format(
            cik=cik,
            accession=accession.replace("-", ""),
            name=recent["primaryDocument"][matches[0]],
        )
        filing = {
            "filing_id": accession,
            "ticker": ticker,
            "company": company["name"],
            "form": "10-Q",
            "period_end": PERIOD,
            "file": f"{accession}.html",
            "source": url,
        }
        filings.append((filing, get(url)))
    return filings
