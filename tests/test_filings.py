import json

import pytest

from dossier_agent import filings, net

TICKERS = {str(i): {"cik_str": cik, "ticker": t, "title": name} for i, (cik, t, name) in enumerate([
    (319201, "KLAC", "KLA CORP"), (1835830, "KVYO", "Klaviyo, Inc."), (820318, "COHR", "COHERENT CORP."),
    (1783879, "HOOD", "Robinhood Markets, Inc."), (1049521, "MRCY", "MERCURY SYSTEMS INC"),
    (1577526, "AI", "C3.ai, Inc."), (1306830, "WHR", "WHIRLPOOL CORP /DE/"),
])}


def names(company, ticker=None):
    return [e["title"] for e in filings.candidates(company, TICKERS, ticker)]


@pytest.mark.parametrize("company,expected", [
    ("Klaviyo", ["Klaviyo, Inc."]),            # used to match KLA CORP
    ("Cohere", []),                            # used to match COHERENT CORP.
    ("Robinhood", ["Robinhood Markets, Inc."]),
    ("Whirlpool", ["WHIRLPOOL CORP /DE/"]),
    ("Mercury", ["MERCURY SYSTEMS INC"]),      # plausible by name; the domain check decides
    ("", []),
])
def test_candidates_match_whole_words(company, expected):
    assert names(company) == expected


def _filer(web, cik, text):
    web[filings.TICKERS_URL] = json.dumps(TICKERS)
    web[f"https://data.sec.gov/submissions/CIK{cik:010d}.json"] = json.dumps({"filings": {"recent": {
        "form": ["4", "8-K"], "filingDate": ["2026-12-02", "2026-12-01"],
        "accessionNumber": ["0-0-1", "0-0-2"], "primaryDocument": ["x.xml", "a.htm"]}}})
    web[f"https://www.sec.gov/Archives/edgar/data/{cik}/002/a.htm"] = f"<p>{text}</p>"


def test_filer_is_used_only_when_its_filing_names_the_domain(web):
    _filer(web, 1049521, "Mercury Systems, www.mrcy.com, reported results.")
    assert filings.discover_filings("Mercury", "mercury.com") == []
    _filer(web, 1835830, "Klaviyo (www.klaviyo.com) reported results.")
    found = filings.discover_filings("Klaviyo", "klaviyo.com")
    assert [f["form"] for f in found] == ["8-K"] and found[0]["filed_at"] == "2026-12-01"


def test_domain_match_is_not_a_substring():
    assert net.mentions_domain("see investors.acme.com/news", "acme.com")
    assert not net.mentions_domain("see www.notacme.com", "acme.com")
