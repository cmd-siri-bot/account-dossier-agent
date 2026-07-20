"""ATS job-board detection: Greenhouse, Lever, Ashby public JSON APIs.

Many careers pages are thin wrappers around one of these three applicant
tracking systems. Detecting the platform from a link/embed on the careers
page and hitting its public API directly gives structured role/department/
location data instead of scraping rendered text — no auth needed, and no LLM
call needed either since the data is already structured. Claims are
synthesized directly via extractor.store_claim(), one per department, so they
still participate in the normal corroboration/verification machinery.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict

from . import extractor, net

logger = logging.getLogger("dossier_agent.ats")

GREENHOUSE_RE = re.compile(r"(?:boards|job-boards)\.greenhouse\.io/([\w-]+)", re.IGNORECASE)
LEVER_RE = re.compile(r"jobs\.lever\.co/([\w-]+)", re.IGNORECASE)
ASHBY_RE = re.compile(r"jobs\.ashbyhq\.com/([\w-]+)", re.IGNORECASE)


def _detect_platform(careers_html: str) -> tuple[str, str] | None:
    for pattern, platform in ((GREENHOUSE_RE, "greenhouse"), (LEVER_RE, "lever"), (ASHBY_RE, "ashby")):
        m = pattern.search(careers_html)
        if m:
            return platform, m.group(1)
    return None


def _fetch_greenhouse(token: str) -> list[dict]:
    # No content=true: we only need title/department/location, and the full HTML
    # job descriptions that flag adds can push large boards past the fetch timeout.
    _, body = net.fetch(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    if not body:
        return []
    data = json.loads(body)
    return [
        {
            "title": j.get("title", ""),
            "department": ", ".join(d.get("name", "") for d in j.get("departments", []) if d.get("name")),
            "location": (j.get("location") or {}).get("name", ""),
        }
        for j in data.get("jobs", [])
    ]


def _fetch_lever(token: str) -> list[dict]:
    _, body = net.fetch(f"https://api.lever.co/v0/postings/{token}?mode=json")
    if not body:
        return []
    data = json.loads(body)
    jobs = []
    for j in data:
        cats = j.get("categories", {})
        jobs.append({
            "title": j.get("text", ""),
            "department": cats.get("team") or cats.get("department") or "",
            "location": cats.get("location", ""),
        })
    return jobs


def _fetch_ashby(token: str) -> list[dict]:
    _, body = net.fetch(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true")
    if not body:
        return []
    data = json.loads(body)
    return [
        {
            "title": j.get("title", ""),
            "department": j.get("department", ""),
            "location": j.get("location", ""),
        }
        for j in data.get("jobs", [])
    ]


_FETCHERS = {"greenhouse": _fetch_greenhouse, "lever": _fetch_lever, "ashby": _fetch_ashby}
_BOARD_URL = {
    "greenhouse": "https://boards.greenhouse.io/{token}",
    "lever": "https://jobs.lever.co/{token}",
    "ashby": "https://jobs.ashbyhq.com/{token}",
}


def _render_line(job: dict) -> str:
    return f"{job['title']} — {job['department'] or 'General'} — {job['location'] or 'Unspecified location'}"


def is_ats_board_url(url: str) -> tuple[str, str] | None:
    """Same detection as _detect_platform, but against a URL instead of page HTML —
    used to recognize a `sources` row we previously registered as an ATS board."""
    return _detect_platform(url)


def fetch_jobs(platform: str, token: str) -> list[dict]:
    return _FETCHERS[platform](token)


def discover_ats_jobs(careers_html: str) -> dict | None:
    """Returns {"platform", "board_url", "jobs", "text"} or None if no ATS detected/no jobs."""
    detected = _detect_platform(careers_html)
    if not detected:
        return None
    platform, token = detected

    jobs = _FETCHERS[platform](token)
    if not jobs:
        return None

    text = "\n".join(_render_line(j) for j in jobs)
    logger.info("detected %s job board (%s): %d open role(s)", platform, token, len(jobs))
    return {
        "platform": platform,
        "board_url": _BOARD_URL[platform].format(token=token),
        "jobs": jobs,
        "text": text,
    }


def synthesize_claims(conn, account_id: int, source_id: int, jobs: list[dict]) -> int:
    """One 'N open {department} roles' claim per department, evidence-quoted against
    the rendered listing stored as this source's raw_text."""
    by_dept: dict[str, list[dict]] = defaultdict(list)
    for j in jobs:
        by_dept[j["department"] or "General"].append(j)

    for dept, dept_jobs in by_dept.items():
        count = len(dept_jobs)
        statement = f"The company has {count} open {dept} role{'s' if count != 1 else ''}."
        quote = _render_line(dept_jobs[0])
        extractor.store_claim(conn, account_id, source_id, "hiring", statement, 1.0, quote)

    conn.commit()
    return len(by_dept)
