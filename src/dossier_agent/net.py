"""Shared HTTP: robots.txt-respecting, rate-limited fetching and HTML cleanup.

Some URLs come from a model, so every hop (redirects included) must resolve to a
public address before it is requested.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from . import config

logger = logging.getLogger("dossier_agent.net")

MAX_REDIRECTS = 5
MAX_BYTES = 25_000_000

_robots_cache: dict[str, RobotFileParser] = {}
_last_request_time = 0.0

# Second-level suffixes where the registrable name sits one label further left.
_TWO_PART_SUFFIXES = {"co", "com", "org", "net", "gov", "ac", "edu"}


def site_of(url_or_domain: str) -> str:
    """Registrable domain: "https://www.blog.acme.co.uk/x" -> "acme.co.uk"."""
    host = urlparse(url_or_domain if "//" in url_or_domain else f"//{url_or_domain}").hostname or ""
    parts = host.lower().strip(".").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _TWO_PART_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def mentions_domain(text: str, domain: str) -> bool:
    """Whole-domain match: "acme.com" is in "www.acme.com" and not in "notacme.com"."""
    site = re.escape(site_of(domain))
    return bool(re.search(rf"(?<![\w-]){site}(?![\w-])", text, re.I))


def is_public_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError, ValueError):
        return False
    return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def _rate_limit() -> None:
    global _last_request_time
    wait = config.REQUEST_INTERVAL_SECONDS - (time.monotonic() - _last_request_time)
    if wait > 0:
        time.sleep(wait)
    _last_request_time = time.monotonic()


def _robots_for(url: str) -> RobotFileParser:
    parsed = urlparse(url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    if root not in _robots_cache:
        rp = RobotFileParser()
        try:
            resp = httpx.get(f"{root}/robots.txt", headers={"User-Agent": config.USER_AGENT},
                             timeout=config.FETCH_TIMEOUT_SECONDS)
            rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
        except (httpx.HTTPError, httpx.InvalidURL):
            rp.parse([])
        _robots_cache[root] = rp
    return _robots_cache[root]


def robots_allowed(url: str) -> bool:
    try:
        return _robots_for(url).can_fetch(config.USER_AGENT, url)
    except Exception:
        return True


def fetch(url: str) -> tuple[int | None, str | None]:
    """(status, body). Body is None on any failure, so callers can treat it as "no page"."""
    for _ in range(MAX_REDIRECTS + 1):
        if not is_public_url(url):
            logger.warning("refusing to fetch %s: not a public web address", url)
            return None, None
        if not robots_allowed(url):
            logger.info("robots.txt disallows %s, skipping", url)
            return None, None
        _rate_limit()
        try:
            resp = httpx.get(url, follow_redirects=False, timeout=config.FETCH_TIMEOUT_SECONDS,
                             headers={"User-Agent": config.USER_AGENT})
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            logger.warning("fetch failed for %s: %s", url, exc)
            return None, None
        if resp.is_redirect and resp.headers.get("location"):
            url = urljoin(url, resp.headers["location"])
            continue
        if resp.status_code >= 400:
            logger.warning("fetch %s -> HTTP %s", url, resp.status_code)
            return resp.status_code, None
        kind = resp.headers.get("content-type", "").lower()
        if len(resp.content) > MAX_BYTES or kind.startswith(("image/", "audio/", "video/", "application/pdf")):
            logger.info("skipping %s: not a readable page (%s)", url, kind or "too large")
            return resp.status_code, None
        return resp.status_code, resp.text
    logger.warning("too many redirects for %s", url)
    return None, None


_BLOCK_TAGS = ("address article aside blockquote br dd div dl dt fieldset figcaption figure footer form "
               "h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table td th tr ul option button").split()


def html_to_text(html: str) -> str:
    """Readable text with line breaks only between blocks.

    Breaking on every tag split "We have <b>200</b> staff" over three lines, so a
    correct verbatim quote of that sentence failed the quote check."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "img", "iframe", "template"]):
        tag.decompose()
    for tag in soup(_BLOCK_TAGS):
        tag.insert_before("\n")
        tag.append("\n")
    lines = (re.sub(r"[ \t\r\f\v\u00a0]+", " ", ln).strip() for ln in soup.get_text(" ").split("\n"))
    return "\n".join(re.sub(r" ([.,;:!?)])", r"\1", ln) for ln in lines if ln)
