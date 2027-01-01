"""GDELT DOC 2.0 news search — Tier 3, free, no API key.

Runs when the research agent did not (offline, or --no-research). Queries GDELT's public article-search index for the company name and fetches
each hit through the same fetch/clean pipeline as fetcher.py, tagged `news`,
tier 3 — the lowest-trust tier, so a lone GDELT article only earns a claim
`single_source` status (schema's own rule), never `verified`, unless it's
independently corroborated by something else.

GDELT itself is just a search index, not a full-text API — this module
fetches the article URL it points to like any other web page. GDELT's free
service is noticeably flakier than SEC EDGAR or a company's own site (seen
during testing: a 429, then a TLS timeout, then a clean 200 for the exact
same query a few seconds apart) — so the query itself gets a couple of
retries with a short backoff. Article fetches are not retried; a handful of
misses out of a handful of articles is fine.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from urllib.parse import quote

from . import net

logger = logging.getLogger("dossier_agent.news")

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
MAX_ARTICLES = 5
QUERY_RETRIES = 3
QUERY_RETRY_DELAY_SECONDS = 5


def _parse_seendate(raw: str) -> str | None:
    try:
        return datetime.strptime(raw[:8], "%Y%m%d").strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def _query_gdelt(company_name: str) -> list[dict]:
    query = quote(f'"{company_name}"')
    url = (
        f"{GDELT_URL}?query={query}&mode=artlist&format=json"
        f"&maxrecords={MAX_ARTICLES * 3}&sort=datedesc&sourcelang=english"
    )
    for attempt in range(1, QUERY_RETRIES + 1):
        _, body = net.fetch(url)
        if body:
            try:
                return json.loads(body).get("articles", [])
            except json.JSONDecodeError:
                logger.warning("GDELT returned unparseable JSON for %r", company_name)
        if attempt < QUERY_RETRIES:
            logger.info("GDELT query failed (attempt %d/%d) — retrying in %ds", attempt, QUERY_RETRIES, QUERY_RETRY_DELAY_SECONDS)
            time.sleep(QUERY_RETRY_DELAY_SECONDS)
    logger.info("GDELT query gave up for %r after %d attempts", company_name, QUERY_RETRIES)
    return []


def discover_news(company_name: str) -> list[dict]:
    """Returns [{"url", "published_date", "html"}] for recent, on-topic articles."""
    articles = _query_gdelt(company_name)
    name_re = re.compile(rf"(?<!\w){re.escape(company_name)}(?!\w)", re.I)  # "Ramp", not "ramping"

    results = []
    for art in articles:
        title = art.get("title", "")
        art_url = art.get("url")
        if not art_url or not name_re.search(title):
            continue
        _, html = net.fetch(art_url)
        if not html:
            continue
        results.append({
            "url": art_url,
            "published_date": _parse_seendate(art.get("seendate", "")),
            "html": html,
        })
        if len(results) >= MAX_ARTICLES:
            break

    logger.info("found %d relevant news article(s) for %r via GDELT", len(results), company_name)
    return results
