"""Newsroom/blog RSS or Atom feed discovery — Tier 1, self-published.

Finds a company's blog/press feed, walks its most recent entries, and fetches
each linked article through the same fetch discipline as fetcher.py (robots.txt,
rate limiting). Each entry's published date flows through to the extractor as a
fallback as_of_date — more reliable than asking the LLM to infer a date from
prose — which is what actually populates section 02 RECENT DEVELOPMENTS.

No new dependency: feeds are parsed with stdlib xml.etree, not feedparser.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

from . import net

logger = logging.getLogger("dossier_agent.newsroom")

FEED_LINK_RE = re.compile(
    r'<link[^>]+(?:type=["\']application/(?:rss|atom)\+xml["\'][^>]*href=["\']([^"\']+)["\']'
    r'|href=["\']([^"\']+)["\'][^>]*type=["\']application/(?:rss|atom)\+xml["\'])',
    re.IGNORECASE,
)

FEED_PATH_GUESSES = [
    "/feed", "/blog/feed", "/blog/rss.xml", "/rss.xml",  # the rest never hit in testing and cost 2s each
]

MAX_ENTRIES = 5
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}


def _find_feed_url(base_url: str, homepage_html: str | None) -> str | None:
    if homepage_html:
        m = FEED_LINK_RE.search(homepage_html)
        if m:
            href = m.group(1) or m.group(2)
            return urljoin(base_url, href)

    for guess in FEED_PATH_GUESSES:
        candidate = urljoin(base_url, guess)
        _, body = net.fetch(candidate)
        if body and ("<rss" in body[:2000].lower() or "<feed" in body[:2000].lower()):
            return candidate
    return None


def _parse_date(raw: str) -> str | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.match(r"\d{4}-\d{2}-\d{2}", raw)  # fractional seconds and other ISO variants
    if m:
        return m[0]
    return None


def _parse_feed(xml_text: str) -> list[dict]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    entries = []
    for item in root.findall(".//item"):  # RSS 2.0
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if link:
            entries.append({"link": link, "pub_date": _parse_date(pub)})

    for entry in root.findall(".//atom:entry", ATOM_NS):  # Atom
        link_el = entry.find("atom:link", ATOM_NS)
        link = link_el.get("href") if link_el is not None else None
        pub = (
            entry.findtext("atom:published", namespaces=ATOM_NS)
            or entry.findtext("atom:updated", namespaces=ATOM_NS)
            or ""
        ).strip()
        if link:
            entries.append({"link": link, "pub_date": _parse_date(pub)})

    return entries


def discover_newsroom_sources(base_url: str, homepage_html: str | None) -> list[dict]:
    """Returns [{url, source_type, status, html, published_date}] for recent entries."""
    feed_url = _find_feed_url(base_url, homepage_html)
    if not feed_url:
        logger.info("no RSS/Atom feed found for %s", base_url)
        return []

    _, feed_body = net.fetch(feed_url)
    if not feed_body:
        return []

    entries = [e for e in _parse_feed(feed_body) if net.site_of(e["link"]) == net.site_of(base_url)][:MAX_ENTRIES]
    logger.info("found feed %s with %d recent entr%s", feed_url, len(entries), "y" if len(entries) == 1 else "ies")

    results = []
    for entry in entries:
        status, html = net.fetch(entry["link"])
        if not html:
            continue
        is_press = any(kw in entry["link"].lower() for kw in ("press", "newsroom"))
        results.append({
            "url": entry["link"],
            "source_type": "press_release" if is_press else "blog",
            "status": status,
            "html": html,
            "published_date": entry.get("pub_date"),
        })
    return results
