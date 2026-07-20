"""SEC EDGAR filings discovery — Tier 2, free, no API key (just a descriptive
User-Agent, already set in config.USER_AGENT).

Looks up a company's CIK from SEC's free ticker/title mapping, pulls its most
recent non-ownership filings, and fetches each one through the same fetch
discipline as net.py. A filing's primaryDocument is usually just a cover
page — the substantive text (e.g. a press release exhibit) lives in sibling
documents in the same accession folder, so each filing's index.json is
walked to concatenate all its .htm documents into one combined text blob.
Each filing's real filed-on date flows through as a fallback as_of_date,
same pattern as newsroom.py's RSS pubDate.

Prioritizes short, event-driven forms (8-K / 6-K for foreign private
issuers) over giant annual/quarterly reports (10-K, 40-F) so the fixed
per-run filing budget is spent on dense, well-dated content rather than
mostly-boilerplate cover pages of a document too large to meaningfully
fit in one LLM call anyway.

SEDAR/SEDAR+ has no comparable public API (the CSA calls one a "longer-term
objective") — a Canadian-only filer with no EDGAR match simply gets no Tier 2
sources. That's an honest gap, not a bug.
"""

from __future__ import annotations

import json
import logging
import re

from . import net

logger = logging.getLogger("dossier_agent.filings")

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
MAX_FILINGS = 5
MAX_DOCS_PER_FILING = 4

FORM_PRIORITY = ["8-K", "6-K", "DEF 14A", "10-Q", "20-F", "10-K", "40-F"]

_SUFFIX_RE = re.compile(r"\b(inc|incorporated|corp|corporation|ltd|limited|llc|co|company)\.?\b", re.IGNORECASE)


def _normalize(name: str) -> str:
    name = _SUFFIX_RE.sub("", name.lower())
    return re.sub(r"[^a-z0-9]+", " ", name).strip()


def _is_noise_form(form: str) -> bool:
    f = form.upper().strip()
    if f in {"3", "3/A", "4", "4/A", "5", "5/A", "144"}:
        return True
    return f.startswith("SCHEDULE 13") or f.startswith("SC 13")


def _priority_index(form: str) -> int:
    try:
        return FORM_PRIORITY.index(form)
    except ValueError:
        return len(FORM_PRIORITY)


def find_cik(company_name: str) -> str | None:
    _, body = net.fetch(TICKERS_URL)
    if not body:
        return None
    data = json.loads(body)
    target = _normalize(company_name)
    if not target:
        return None
    for entry in data.values():
        title_norm = _normalize(entry.get("title", ""))
        if title_norm and (title_norm == target or title_norm.startswith(target) or target.startswith(title_norm)):
            return str(entry["cik_str"]).zfill(10)
    return None


def _list_filing_documents(cik_int: str, accession_nodash: str) -> list[str]:
    _, body = net.fetch(f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_nodash}/index.json")
    if not body:
        return []
    data = json.loads(body)
    return [
        item["name"] for item in data.get("directory", {}).get("item", [])
        if item.get("name", "").lower().endswith((".htm", ".html")) and "index" not in item["name"].lower()
    ]


def discover_filings(company_name: str) -> list[dict]:
    """Returns [{"url", "form", "filed_at", "text"}] for the most recent, most
    relevant filings — text is already the concatenated, cleaned content of
    every document in that filing."""
    cik = find_cik(company_name)
    if not cik:
        logger.info("no EDGAR filer found for %r", company_name)
        return []

    _, body = net.fetch(f"https://data.sec.gov/submissions/CIK{cik}.json")
    if not body:
        return []
    data = json.loads(body)
    recent = data.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    accessions = recent.get("accessionNumber", [])
    primary_docs = recent.get("primaryDocument", [])

    candidates = [
        {"form": form, "filed_at": filed_at, "accession": accession, "doc": doc}
        for form, filed_at, accession, doc in zip(forms, dates, accessions, primary_docs)
        if doc and not _is_noise_form(form)
    ]
    candidates.sort(key=lambda c: c["filed_at"], reverse=True)
    candidates.sort(key=lambda c: _priority_index(c["form"]))
    candidates = candidates[:MAX_FILINGS]

    cik_int = str(int(cik))
    results = []
    for c in candidates:
        accession_nodash = c["accession"].replace("-", "")
        doc_names = _list_filing_documents(cik_int, accession_nodash) or [c["doc"]]

        texts = []
        for name in doc_names[:MAX_DOCS_PER_FILING]:
            _, html = net.fetch(f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_nodash}/{name}")
            if html:
                texts.append(net.html_to_text(html))
        if not texts:
            continue

        results.append({
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_nodash}/{c['doc']}",
            "form": c["form"],
            "filed_at": c["filed_at"],
            "text": "\n\n---\n\n".join(texts),
        })

    logger.info("found %d recent filing(s) for %r (CIK %s)", len(results), company_name, cik)
    return results
