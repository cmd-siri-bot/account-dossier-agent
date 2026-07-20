"""Shared HTTP primitives: robots.txt-respecting, rate-limited fetch + HTML cleanup.

Split out of fetcher.py so other discovery modules (newsroom.py, and future
filings/news fetchers) can reuse the same fetch discipline without importing
fetcher.py itself (which would create a circular import once fetcher.py starts
calling back into those modules).
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from . import config

logger = logging.getLogger("dossier_agent.net")

_robots_cache: dict[str, RobotFileParser] = {}
_last_request_time = 0.0


def _rate_limit() -> None:
    global _last_request_time
    elapsed = time.monotonic() - _last_request_time
    wait = config.REQUEST_INTERVAL_SECONDS - elapsed
    if wait > 0:
        time.sleep(wait)
    _last_request_time = time.monotonic()


def _robots_for(url: str) -> RobotFileParser:
    parsed = urlparse(url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    if root not in _robots_cache:
        rp = RobotFileParser()
        rp.set_url(f"{root}/robots.txt")
        try:
            resp = httpx.get(
                f"{root}/robots.txt",
                headers={"User-Agent": config.USER_AGENT},
                timeout=config.FETCH_TIMEOUT_SECONDS,
            )
            rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
        except httpx.HTTPError:
            rp.parse([])
        _robots_cache[root] = rp
    return _robots_cache[root]


def robots_allowed(url: str) -> bool:
    try:
        return _robots_for(url).can_fetch(config.USER_AGENT, url)
    except Exception:
        return True


def fetch(url: str) -> tuple[int | None, str | None]:
    if not robots_allowed(url):
        logger.info("robots.txt disallows %s — skipping", url)
        return None, None
    _rate_limit()
    try:
        resp = httpx.get(
            url,
            follow_redirects=True,
            timeout=config.FETCH_TIMEOUT_SECONDS,
            headers={"User-Agent": config.USER_AGENT},
        )
        if resp.status_code >= 400:
            logger.warning("fetch %s -> HTTP %s", url, resp.status_code)
            return resp.status_code, None
        return resp.status_code, resp.text
    except httpx.HTTPError as exc:
        logger.warning("fetch failed for %s: %s", url, exc)
        return None, None


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "img", "iframe"]):
        tag.decompose()
    lines = [ln.strip() for ln in soup.get_text("\n").splitlines()]
    return "\n".join(ln for ln in lines if ln)
