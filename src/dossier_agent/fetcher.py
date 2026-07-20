"""Scout stage: discover a handful of Tier 1 pages for a domain and cache them in `sources`.

Caching has two tiers:
  1. Account-level: if the account already has sources stored and --refetch was not
     passed, skip the network entirely and reuse what's in the DB.
  2. Content-level: on a --refetch run, if a page's cleaned-text hash is unchanged
     from what's stored, keep the row (updates fetched_at) but flag no extraction needed.

`store_page` is the shared single-page cache/upsert primitive — newsroom.py (and
future filings/news fetchers) call it too, so every source type goes through the
same hashing/caching logic regardless of where it was discovered.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import ats, filings, net, news, newsroom

logger = logging.getLogger("dossier_agent.fetcher")

CATEGORY_KEYWORDS = {
    "other": ["about"],
    "product_page": ["product", "platform", "solutions", "features"],
    "pricing": ["pricing", "plans"],
    "careers": ["careers", "jobs", "join-us", "join our team", "hiring"],
}

COMMON_PATH_GUESSES = {
    "other": ["/about", "/about-us", "/company/about", "/company"],
    "product_page": ["/product", "/products", "/platform"],
    "pricing": ["/pricing"],
    "careers": ["/careers", "/jobs"],
}


def _has_claims(conn: sqlite3.Connection, source_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM claim_sources WHERE source_id = ? LIMIT 1", (source_id,)
    ).fetchone() is not None


def discover_and_fetch(base_url: str) -> dict[str, dict]:
    """Homepage + nav-linked (or guessed) about/product/pricing/careers pages."""
    results: dict[str, dict] = {}

    status, html = net.fetch(base_url)
    results["website"] = {"url": base_url, "status": status, "html": html}

    links: list[tuple[str, str]] = []
    if html:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            text = a.get_text(" ", strip=True).lower()
            abs_url = urljoin(base_url, href)
            if abs_url.startswith(("http://", "https://")):
                links.append((text, abs_url))

    for source_type, keywords in CATEGORY_KEYWORDS.items():
        chosen = next(
            (url for text, url in links if any(kw in f"{text} {url.lower()}" for kw in keywords)),
            None,
        )
        if chosen:
            s, h = net.fetch(chosen)
            if h:
                results[source_type] = {"url": chosen, "status": s, "html": h}
            continue

        for guess in COMMON_PATH_GUESSES[source_type]:
            candidate = urljoin(base_url, guess)
            if candidate == base_url:
                continue
            s, h = net.fetch(candidate)
            if h:
                results[source_type] = {"url": candidate, "status": s, "html": h}
                break

    return results


def store_page(
    conn: sqlite3.Connection,
    account_id: int,
    url: str,
    source_type: str,
    tier: int,
    status: int | None,
    html: str,
    published_date: str | None = None,
) -> dict | None:
    """Cleans, hashes, and upserts one HTML page into `sources`. Returns None if
    the page had no extractable text."""
    return _upsert_source(conn, account_id, url, source_type, tier, status, net.html_to_text(html), published_date)


def store_text(
    conn: sqlite3.Connection,
    account_id: int,
    url: str,
    source_type: str,
    tier: int,
    text: str,
    published_date: str | None = None,
) -> dict | None:
    """Like store_page, but for already-clean text (e.g. a rendered API response)
    that shouldn't go through HTML stripping."""
    return _upsert_source(conn, account_id, url, source_type, tier, None, text, published_date)


def _upsert_source(
    conn: sqlite3.Connection,
    account_id: int,
    url: str,
    source_type: str,
    tier: int,
    status: int | None,
    text: str,
    published_date: str | None = None,
) -> dict | None:
    if not text.strip():
        return None
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    prior = conn.execute(
        "SELECT id, content_hash FROM sources WHERE account_id = ? AND url = ?",
        (account_id, url),
    ).fetchone()

    cur = conn.execute(
        """
        INSERT INTO sources (account_id, url, source_type, tier, http_status, content_hash, raw_text, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(account_id, url) DO UPDATE SET
            source_type = excluded.source_type,
            tier = excluded.tier,
            http_status = excluded.http_status,
            content_hash = excluded.content_hash,
            raw_text = excluded.raw_text,
            fetched_at = excluded.fetched_at
        RETURNING id
        """,
        (account_id, url, source_type, tier, status, content_hash, text),
    )
    source_id = cur.fetchone()["id"]
    conn.commit()

    content_changed = prior is None or prior["content_hash"] != content_hash
    never_extracted = not content_changed and not _has_claims(conn, source_id)
    needs_extraction = content_changed or never_extracted

    if never_extracted:
        # Content is unchanged, but nothing was ever successfully extracted from
        # it (e.g. a previous run crashed/timed out between fetch and extract).
        # Don't let a hash match mask a source that's never actually been mined.
        logger.info("content unchanged for %s but no claims on record — re-extracting", url)
    elif not needs_extraction:
        logger.info("content unchanged for %s — skipping extraction", url)
    else:
        logger.info(
            "fetched %s (%s, tier %d, %d chars)%s",
            url, source_type, tier, len(text), " [changed]" if prior else " [new]",
        )

    return {
        "source_id": source_id,
        "url": url,
        "source_type": source_type,
        "raw_text": text,
        "needs_extraction": needs_extraction,
        "published_date": published_date,
    }


def fetch_sources(
    conn: sqlite3.Connection, account_id: int, domain: str, company_name: str, refetch: bool = False
) -> list[dict]:
    existing_rows = conn.execute(
        "SELECT id, url, source_type, raw_text FROM sources WHERE account_id = ?", (account_id,)
    ).fetchall()

    if existing_rows and not refetch:
        logger.info(
            "cache hit: %d source(s) already stored for this account — skipping fetch (use --refetch to force)",
            len(existing_rows),
        )
        results = []
        for r in existing_rows:
            needs_extraction = not _has_claims(conn, r["id"])
            if needs_extraction:
                logger.info("%s was fetched but never extracted — re-extracting", r["url"])
            results.append({
                "source_id": r["id"],
                "url": r["url"],
                "source_type": r["source_type"],
                "raw_text": r["raw_text"],
                "needs_extraction": needs_extraction,
                "published_date": None,
            })
        return results

    base_url = domain if domain.startswith("http") else f"https://{domain}"
    logger.info("scouting %s for Tier 1 pages", base_url)
    pages = discover_and_fetch(base_url)

    results = []
    for source_type, info in pages.items():
        if not info.get("html"):
            continue
        stored = store_page(conn, account_id, info["url"], source_type, 1, info.get("status"), info["html"])
        if stored:
            results.append(stored)

    careers_html = pages.get("careers", {}).get("html")
    if careers_html:
        ats_board = ats.discover_ats_jobs(careers_html)
        if ats_board:
            stored = store_text(conn, account_id, ats_board["board_url"], "careers", 1, ats_board["text"])
            if stored:
                results.append(stored)

    newsroom_entries = newsroom.discover_newsroom_sources(base_url)
    for entry in newsroom_entries:
        stored = store_page(
            conn, account_id, entry["url"], entry["source_type"], 1, entry.get("status"), entry["html"],
            published_date=entry.get("published_date"),
        )
        if stored:
            results.append(stored)

    for filing in filings.discover_filings(company_name):
        stored = store_text(
            conn, account_id, filing["url"], "filing", 2, filing["text"],
            published_date=filing["filed_at"],
        )
        if stored:
            results.append(stored)

    for article in news.discover_news(company_name):
        stored = store_page(
            conn, account_id, article["url"], "news", 3, None, article["html"],
            published_date=article.get("published_date"),
        )
        if stored:
            results.append(stored)

    return results
