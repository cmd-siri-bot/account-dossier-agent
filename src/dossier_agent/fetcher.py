"""Scout stage: collect pages for a company and cache them in `sources`.

Three ways in, all ending at `store_text`:
  - the company's own site (homepage, about, product, pricing, careers, feed), tier 1
  - job boards (tier 1) and SEC filings (tier 2)
  - URLs proposed by the research agent, or GDELT news when it did not run (mostly tier 3)

The tier is decided here from the URL, never by whoever proposed it.

Caching: without --refetch, an account with stored sources skips the network.
`extraction_key` records which text, prompt and model produced a source's claims,
so a page is re-read when any of them changes and never otherwise, including a
page that legitimately yielded nothing.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from urllib.parse import quote, urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup

from . import ats, filings, net, news, newsroom

logger = logging.getLogger("dossier_agent.fetcher")

PAGE_PATTERNS = {
    "about": re.compile(r"\babout\b|\bcompany\b|\bwho we are\b", re.I),
    "product_page": re.compile(r"\bproducts?\b|\bplatform\b|\bsolutions\b|\bfeatures\b", re.I),
    "pricing": re.compile(r"\bpricing\b|\bplans\b", re.I),
    "careers": re.compile(r"\bcareers?\b|\bjobs\b|\bjoin[- ]us\b|\bjoin our team\b|\bhiring\b", re.I),
}
PATH_GUESSES = {
    "about": ["/about", "/about-us", "/company"],
    "product_page": ["/product", "/products", "/platform"],
    "pricing": ["/pricing"],
    "careers": ["/careers", "/jobs"],
}
# "about" is an ordinary page of the company's own site, so the pain map can see it.
SOURCE_TYPE = {"about": "website"}
MIN_PAGE_CHARS = 200
# On a publishing platform, anyone can own jane.substack.com or substack.com/@jane. Only these
# subdomains speak for the company; any other is treated like an outside site.
COMPANY_SUBDOMAINS = {
    "", "www", "about", "blog", "blogs", "careers", "jobs", "company", "corporate", "corp", "news", "newsroom", "press",
    "media", "ir", "investor", "investors", "docs", "developer", "developers", "engineering", "help", "support",
    "status", "trust", "security", "pricing", "learn", "resources",
}
USER_PAGE_RE = re.compile(r"^/(@|~|u/|users?/|profiles?/|notes?/|in/)", re.I)


def discover_and_fetch(base_url: str) -> dict[str, dict]:
    """Homepage plus the best nav-linked (or guessed) page of each kind."""
    status, html = net.fetch(base_url)
    results = {"website": {"url": base_url, "status": status, "html": html}}
    site = net.site_of(base_url)

    links: list[tuple[str, str]] = []
    for a in BeautifulSoup(html or "", "html.parser").find_all("a", href=True):
        url = quote(urldefrag(urljoin(base_url, a["href"].strip()))[0], safe="/:?&=%#+,;@~!$'()*[]")
        if url.startswith(("http://", "https://")):
            links.append((a.get_text(" ", strip=True), url))

    used = {base_url.rstrip("/")}
    for kind, pattern in PAGE_PATTERNS.items():
        # Stay on the company's own site: "about" also appears in links to other people's.
        guesses = {g for g in PATH_GUESSES[kind]}
        options = [
            (urlparse(url).path.rstrip("/") not in guesses, len(url), url) for text, url in links
            if (net.site_of(url) == site or (kind == "careers" and ats.detect(url)))
            and url.rstrip("/") not in used
            and (pattern.search(text) or pattern.search(re.sub(r"[/_-]", " ", url.split("//", 1)[-1].partition("/")[2])))
        ]
        # A conventional path first, then the shortest: the section page, not something deep inside it.
        chosen = [url for *_, url in sorted(set(options))[:2]] or [urljoin(base_url, g) for g in PATH_GUESSES[kind]]
        for url in chosen:
            status, page = net.fetch(url)
            if page:
                results[kind] = {"url": url, "status": status, "html": page}
                used.add(url.rstrip("/"))
                break
    return results


def speaks_for_company(url: str, domain: str) -> bool:
    site, host = net.site_of(domain), (urlparse(url).hostname or "").lower()
    if net.site_of(url) != site or USER_PAGE_RE.match(urlparse(url).path):
        return False
    own = (urlparse(domain if "//" in domain else f"//{domain}").hostname or "").lower()
    return host == own or host.removesuffix(site).rstrip(".") in COMPANY_SUBDOMAINS


def classify(url: str, domain: str, kind: str | None = None) -> tuple[str, int]:
    """(source_type, tier) for a URL. `kind` is a hint and can never raise trust."""
    if ats.detect(url):
        return "careers", 1
    if net.site_of(url) == "sec.gov":
        return "filing", 2
    if speaks_for_company(url, domain):
        allowed = ("website", "product_page", "pricing", "careers", "blog", "press_release")
        return (kind if kind in allowed else "website"), 1
    return ("press_release" if kind == "press_release" else "news"), 3


def store_text(
    conn: sqlite3.Connection, account_id: int, url: str, source_type: str, tier: int, text: str,
    published_date: str | None = None, status: int | None = None,
) -> int | None:
    """Upserts one page of clean text. Returns its source id, or None for an empty page."""
    if not text.strip():
        return None
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    source_id = conn.execute(
        """
        INSERT INTO sources (account_id, url, source_type, tier, http_status, content_hash, raw_text, published_date)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(account_id, url) DO UPDATE SET
            source_type = excluded.source_type, tier = excluded.tier, http_status = excluded.http_status,
            content_hash = excluded.content_hash, raw_text = excluded.raw_text, fetched_at = datetime('now'),
            published_date = COALESCE(excluded.published_date, sources.published_date)
        RETURNING id
        """,
        (account_id, url, source_type, tier, status, content_hash, text, published_date),
    ).fetchone()["id"]
    conn.commit()
    logger.info("stored %s (%s, tier %d, %d chars)", url, source_type, tier, len(text))
    return source_id


def stored_sources(conn: sqlite3.Connection, account_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, url, source_type, tier, raw_text, content_hash, published_date, extraction_key, rejected_reason "
        "FROM sources WHERE account_id = ? ORDER BY id", (account_id,))]


def _same_name(token: str, name: str, domain: str) -> bool:
    """Whether a job-board token plausibly belongs to this company: "stackadapt" or "acmeinc" for acme.com."""
    fold = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
    label, token = fold(net.site_of(domain).split(".")[0]), fold(token)
    return token.startswith(label) or label.startswith(token) or token.startswith(fold(name))


def fetch_proposed(conn: sqlite3.Connection, account_id: int, name: str, domain: str, proposals: list[dict]) -> int:
    """Re-fetches pages the research agent proposed. What the agent said about them is not used."""
    stored = 0
    for p in proposals:
        found = ats.detect(p["url"])
        if found:
            board = ats.discover_ats_jobs(p["url"]) if _same_name(found[1], name, domain) else None
            if board:
                stored += store_text(conn, account_id, board["board_url"], "careers", 1, board["text"]) is not None
            else:
                logger.info("job board not used (no jobs, or another company's): %s", p["url"])
            continue
        status, html = net.fetch(p["url"])
        text = net.html_to_text(html) if html else ""
        if len(text) < MIN_PAGE_CHARS:
            logger.info("proposed source not readable by us, dropped: %s", p["url"])
            continue
        source_type, tier = classify(p["url"], domain, p.get("kind"))
        stored += store_text(conn, account_id, p["url"], source_type, tier, text,
                             p.get("published_date"), status) is not None
    return stored


def fetch_site(conn: sqlite3.Connection, account_id: int, domain: str) -> tuple[str, str | None]:
    """The company's own pages and job board. Returns (base url, homepage html)."""
    base_url = domain if domain.startswith("http") else f"https://{domain}"
    pages = discover_and_fetch(base_url)
    for kind, page in pages.items():
        if page["html"]:
            store_text(conn, account_id, page["url"], SOURCE_TYPE.get(kind, kind), 1,
                       net.html_to_text(page["html"]), status=page["status"])
    # The board link is usually on the careers page, sometimes only in the site footer.
    for kind in ("careers", "website"):
        page = pages.get(kind) or {}
        board = ats.discover_ats_jobs(f"{page['url']} {page['html']}") if page.get("html") else None
        if board:
            break
    else:
        board = ats.find_board(domain)
    if board:
        store_text(conn, account_id, board["board_url"], "careers", 1, board["text"])
    return base_url, pages["website"]["html"]


def fetch_company(
    conn: sqlite3.Connection, account_id: int, name: str, domain: str,
    ticker: str | None = None, use_news_index: bool = True,
) -> None:
    """Everything that does not need a model: own site, feed, job board, SEC filings, GDELT."""
    base_url, homepage = fetch_site(conn, account_id, domain)
    for entry in newsroom.discover_newsroom_sources(base_url, homepage):
        store_text(conn, account_id, entry["url"], entry["source_type"], 1, net.html_to_text(entry["html"]),
                   entry.get("published_date"), entry.get("status"))
    for filing in filings.discover_filings(name, domain, ticker):
        store_text(conn, account_id, filing["url"], "filing", 2, filing["text"], filing["filed_at"])
    if use_news_index:
        for article in news.discover_news(name):
            store_text(conn, account_id, article["url"], "news", 3, net.html_to_text(article["html"]),
                       article.get("published_date"))
