"""SEC EDGAR filings: Tier 2, free, no API key.

Finding the right filer matters more than finding a filer. The first version
took the first ticker-file entry whose name started the same way, which matched
Klaviyo to KLA Corp and Cohere to Coherent Corp. Now a filer is used only when:
  1. its name equals the company's name, or extends it by whole words
     ("Robinhood" -> "Robinhood Markets"), and
  2. one of its own filings mentions the company's web domain.
No confirmation means no filings. A missing source is better than another
company's revenue.

A filing's primaryDocument is often just a cover page, so the sibling documents
(press-release exhibits) in the same accession are read too. SEDAR+ has no public
API, so a Canadian-only filer simply gets no Tier 2 sources.
"""

from __future__ import annotations

import json
import logging
import re

from . import net

logger = logging.getLogger("dossier_agent.filings")

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
MAX_CURRENT_REPORTS = 4
MAX_DOCS_PER_FILING = 4
MAX_CANDIDATES = 3
CURRENT_FORMS = ("8-K", "6-K", "10-Q")
ANNUAL_FORMS = ("10-K", "20-F", "40-F")

_SUFFIX_RE = re.compile(
    r"\b(inc|incorporated|corp|corporation|ltd|limited|llc|plc|co|company|holdings?|group|"
    r"n\.?v|s\.?a|ag|se)\b\.?", re.I)
_STATE_RE = re.compile(r"/[a-z]{2,3}/?\s*$", re.I)


def _words(name: str) -> list[str]:
    name = _SUFFIX_RE.sub(" ", _STATE_RE.sub("", name.lower()))
    return re.sub(r"[^a-z0-9]+", " ", name).split()


def candidates(company_name: str, tickers: dict, ticker: str | None = None) -> list[dict]:
    """Plausible filers, best first: given ticker, exact name, then whole-word extensions."""
    target = _words(company_name)
    if not target:
        return []
    ranked: dict[int, tuple] = {}
    for entry in tickers.values():
        name = _words(entry.get("title", ""))
        same = name == target
        extends = len(name) > len(target) and name[: len(target)] == target
        by_ticker = bool(ticker) and entry.get("ticker", "").upper() == ticker.upper() and (
            set(name) & set(target))
        if same or extends or by_ticker:
            rank = (not by_ticker, not same, len(name))
            cik = entry["cik_str"]
            if cik not in ranked or rank < ranked[cik][0]:
                ranked[cik] = (rank, entry)
    return [e for _, e in sorted(ranked.values(), key=lambda r: r[0])][:MAX_CANDIDATES]


def _submissions(cik: str) -> list[dict]:
    _, body = net.fetch(f"https://data.sec.gov/submissions/CIK{cik}.json")
    if not body:
        return []
    recent = json.loads(body).get("filings", {}).get("recent", {})
    rows = zip(recent.get("form", []), recent.get("filingDate", []),
               recent.get("accessionNumber", []), recent.get("primaryDocument", []))
    return [{"form": f, "filed_at": d, "accession": a.replace("-", ""), "doc": doc}
            for f, d, a, doc in rows if doc]


def _documents(cik_int: str, filing: dict) -> list[str]:
    _, body = net.fetch(f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{filing['accession']}/index.json")
    items = json.loads(body).get("directory", {}).get("item", []) if body else []
    names = [i["name"] for i in items
             if re.search(r"\.html?$", i.get("name", ""), re.I) and "index" not in i["name"].lower()
             and not re.fullmatch(r"R\d+\.htm", i["name"])]
    return [filing["doc"], *(n for n in names if n != filing["doc"])]


def _read(cik_int: str, filing: dict) -> str:
    limit = 1 if filing["form"] in ANNUAL_FORMS else MAX_DOCS_PER_FILING
    texts = []
    for name in _documents(cik_int, filing)[:limit]:
        _, html = net.fetch(f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{filing['accession']}/{name}")
        if html:
            texts.append(net.html_to_text(html))
    return "\n\n---\n\n".join(texts)


def discover_filings(company_name: str, domain: str, ticker: str | None = None) -> list[dict]:
    """[{"url", "form", "filed_at", "text"}] for the confirmed filer, or [] when none is confirmed."""
    _, body = net.fetch(TICKERS_URL)
    if not body:
        return []
    for entry in candidates(company_name, json.loads(body), ticker):
        cik_int = str(entry["cik_str"])
        rows = _submissions(cik_int.zfill(10))
        current = [r for r in rows if r["form"] in CURRENT_FORMS][:MAX_CURRENT_REPORTS]
        annual = [r for r in rows if r["form"] in ANNUAL_FORMS][:1]
        read = [{**f, "text": _read(cik_int, f)} for f in annual + current]
        read = [f for f in read if f["text"]]
        if not any(net.mentions_domain(f["text"], domain) for f in read):
            logger.info("EDGAR filer %r (CIK %s) never mentions %s: not the same company, skipping",
                        entry["title"], cik_int, domain)
            continue
        logger.info("EDGAR filer confirmed: %r (CIK %s), %d filing(s)", entry["title"], cik_int, len(read))
        return [{
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{f['accession']}/{f['doc']}",
            "form": f["form"], "filed_at": f["filed_at"], "text": f["text"],
        } for f in read]
    logger.info("no confirmed EDGAR filer for %r", company_name)
    return []
