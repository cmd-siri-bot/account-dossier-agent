"""ATS job boards: Greenhouse, Lever and Ashby public JSON APIs.

Many careers pages are thin wrappers around one of these. Reading the board
directly gives exact titles, departments and locations with no model call.

Two kinds of claim come out of a board:
  - one per department, naming the titles: "has 4 open Finance roles: AP Specialist (3), Controller (1)."
  - one per finance-related title, with its count, which is what the pain map matches on.
Both are quoted from the contiguous block of listings that proves the count.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict

from . import net

logger = logging.getLogger("dossier_agent.ats")

_GREENHOUSE_EMBED_RE = re.compile(
    r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/embed/[^\s\"'<>]*?[?&](?:amp;)?for=([\w-]+)", re.I)
_GREENHOUSE_RE = re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?!embed\b)([\w-]+)", re.I)
_GREENHOUSE_API_RE = re.compile(r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)", re.I)
_LEVER_RE = re.compile(r"jobs\.(?:eu\.)?lever\.co/([\w-]+)", re.I)
_ASHBY_RE = re.compile(r"jobs\.ashbyhq\.com/([\w%.-]+)", re.I)
_PATTERNS = (
    (_GREENHOUSE_EMBED_RE, "greenhouse"), (_GREENHOUSE_API_RE, "greenhouse"), (_GREENHOUSE_RE, "greenhouse"),
    (_LEVER_RE, "lever"), (_ASHBY_RE, "ashby"),
)

# Titles worth a claim of their own. Broad on purpose: icp.yaml decides what matters.
FINANCE_TITLE_RE = re.compile(
    r"accounts?\s+(payable|receivable)|\bA[PR]\b|accountant|accounting|bookkeep|controller|"
    r"\bCFO\b|chief\s+(financial|accounting)|financ|payroll|treasur|procure|purchas|"
    r"\btax\b|\baudit|rev\s?ops|revenue\s+operations|biz\s?ops|\bERP\b|netsuite|intacct", re.I)
MAX_TITLES_IN_STATEMENT = 8


def detect(text: str) -> tuple[str, str] | None:
    """(platform, board token) from a URL or a page's HTML."""
    for pattern, platform in _PATTERNS:
        m = pattern.search(text)
        if m:
            return platform, m.group(1)
    return None


is_ats_board_url = detect


def _get_json(url: str):
    _, body = net.fetch(url)
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        logger.warning("%s did not return JSON", url)
        return None


def _job(title, department, location) -> dict:
    clean = lambda s: re.sub(r"\s+", " ", s or "").strip()  # noqa: E731
    return {"title": clean(title), "department": clean(department), "location": clean(location)}


def _fetch_greenhouse(token: str) -> list[dict]:
    # /departments carries the department tree. /jobs alone often omits it.
    data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/departments")
    jobs: dict[object, dict] = {}
    for dept in (data or {}).get("departments", []):
        for j in dept.get("jobs", []):
            name = "" if dept.get("name", "").lower() == "no department" else dept.get("name")
            jobs[j.get("id")] = _job(j.get("title"), name, (j.get("location") or {}).get("name"))
    if jobs:
        return list(jobs.values())
    data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    return [_job(j.get("title"), "", (j.get("location") or {}).get("name")) for j in (data or {}).get("jobs", [])]


def _fetch_lever(token: str) -> list[dict]:
    data = _get_json(f"https://api.lever.co/v0/postings/{token}?mode=json")
    rows = data if isinstance(data, list) else []
    return [_job(j.get("text"), (c := j.get("categories") or {}).get("department") or c.get("team"), c.get("location"))
            for j in rows]


def _fetch_ashby(token: str) -> list[dict]:
    data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    return [_job(j.get("title"), j.get("department"), j.get("location")) for j in (data or {}).get("jobs", [])
            if j.get("isListed", True)]


_FETCHERS = {"greenhouse": _fetch_greenhouse, "lever": _fetch_lever, "ashby": _fetch_ashby}
_BOARD_URL = {
    "greenhouse": "https://boards.greenhouse.io/{token}",
    "lever": "https://jobs.lever.co/{token}",
    "ashby": "https://jobs.ashbyhq.com/{token}",
}


_BODY_URL = {  # the cheapest response that carries the job descriptions
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{token}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{token}",
}


def find_board(domain: str) -> dict | None:
    """A board whose address is the company's name, for careers pages that only load jobs with JavaScript.

    The name alone proves nothing ("bolt", "front"). The postings have to mention the company's domain."""
    token = net.site_of(domain).split(".")[0]
    for platform, url in _BODY_URL.items():
        _, body = net.fetch(url.format(token=token))
        if body and net.mentions_domain(body, domain):
            return discover_ats_jobs(_BOARD_URL[platform].format(token=token))
    return None


def fetch_jobs(platform: str, token: str) -> list[dict]:
    return [j for j in _FETCHERS[platform](token) if j["title"]]


def _plural(n: int) -> str:
    return "role" if n == 1 else "roles"


def _grouped(jobs: list[dict]) -> dict[str, list[dict]]:
    by_dept: dict[str, list[dict]] = defaultdict(list)
    for j in jobs:
        by_dept[j["department"] or "Unassigned"].append(j)
    return {d: sorted(by_dept[d], key=lambda j: (j["title"], j["location"])) for d in sorted(by_dept)}


def _line(job: dict) -> str:
    return f"{job['title']} ({job['location'] or 'location not listed'})"


def _title_of(line: str) -> str:
    return re.sub(r" \([^()]*(?:\([^()]*\)[^()]*)*\)$", "", line)


def _block(dept: str, jobs: list[dict]) -> str:
    return "\n".join([f"{dept}: {len(jobs)} open {_plural(len(jobs))}", *map(_line, jobs)])


def render_board(jobs: list[dict]) -> str:
    """The stored page text: one contiguous block per department, sorted, so quotes are stable."""
    return "\n\n".join(_block(d, js) for d, js in _grouped(jobs).items())


def discover_ats_jobs(careers_html: str) -> dict | None:
    """{"platform", "board_url", "jobs", "text"}, or None when there is no board or no jobs."""
    detected = detect(careers_html)
    if not detected:
        return None
    platform, token = detected
    jobs = fetch_jobs(platform, token)
    if not jobs:
        return None
    logger.info("detected %s job board (%s): %d open role(s)", platform, token, len(jobs))
    return {"platform": platform, "board_url": _BOARD_URL[platform].format(token=token),
            "jobs": jobs, "text": render_board(jobs)}


def claims_from_board(text: str) -> list[dict]:
    """Rebuilds claims from the stored board text, so they always match what was quoted."""
    claims = []
    for block in text.split("\n\n"):
        header, *lines = block.split("\n")
        m = re.fullmatch(r"(.+): (\d+) open roles?", header)
        if not m or not lines:
            continue
        dept, count = m[1], int(m[2])
        titles = Counter(map(_title_of, lines))
        listed = ", ".join(f"{t} ({n})" for t, n in titles.most_common(MAX_TITLES_IN_STATEMENT))
        more = len(titles) - MAX_TITLES_IN_STATEMENT
        where = f"{dept} " if dept != "Unassigned" else ""
        claims.append({
            "statement": f"The company has {count} open {where}{_plural(count)}: {listed}"
                         + (f", and {more} other {'title' if more == 1 else 'titles'}." if more > 0 else "."),
            "evidence_quote": block,
        })
        for title, n in titles.items():
            if FINANCE_TITLE_RE.search(title):
                rows = "\n".join(ln for ln in lines if _title_of(ln) == title)
                claims.append({
                    "statement": f'The company has {n} open "{title}" {_plural(n)}.',
                    "evidence_quote": rows,
                })
    return claims
