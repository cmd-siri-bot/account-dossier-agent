"""Render stage: the markdown dossier, built only from stored claims.

Every section is a query. A company with little to show gets short sections that say
so. Nothing is written here that a claim does not already say, and the header reports
counts, not a verdict on its own quality.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path

from . import config, pressures

RECENT_DAYS = 90
QUOTE_CHARS = 400
MAX_EVIDENCE = 4
SECTION_LIMIT = 8  # front-page facts per section when nobody has picked them
PROFILE_LABELS = {
    "employees": "Employees", "hq_country": "HQ country", "funding_stage": "Funding stage",
    "industry": "Industry", "ticker": "Ticker", "competes_with_us": "Sells a competing product",
}


def load_claims(conn: sqlite3.Connection, account_id: int, include_unverified: bool) -> list[dict]:
    statuses = ["verified", "single_source"] + (["unverified"] if include_unverified else [])
    rows = conn.execute(
        f"SELECT id, statement, category, status, notes, as_of_date FROM claims WHERE account_id = ? "
        f"AND status IN ({','.join('?' * len(statuses))}) ORDER BY id", (account_id, *statuses)).fetchall()
    claims = []
    for row in rows:
        sources = conn.execute(
            "SELECT cs.evidence_quote, s.url, s.tier, s.fetched_at FROM claim_sources cs "
            "JOIN sources s ON s.id = cs.source_id WHERE cs.claim_id = ? ORDER BY s.tier, s.id", (row["id"],)).fetchall()
        if sources:
            claims.append({**dict(row), "sources": [dict(r) for r in sources]})
    return claims


def _is_recent(claim: dict) -> bool:
    try:
        age = (date.today() - date.fromisoformat((claim["as_of_date"] or "")[:10])).days
    except ValueError:
        return False
    return 0 <= age <= RECENT_DAYS


def _dated(claim: dict) -> str:
    """" (2026-09-30)", or nothing when the sentence already says it.

    A page that says "in 2021" comes back as 2021-01-01. Show the year, not a day nobody stated."""
    day = claim["as_of_date"] or ""
    if not day or day[:4] in claim["statement"]:
        return ""
    return f" ({day[:4] if day.endswith('-01-01') else day})"


def _bullets(claims: list[dict], empty: str) -> str:
    if not claims:
        return f"_{empty}_"
    lines = []
    for c in claims:
        dated = _dated(c)
        flag = "" if c["status"] == "verified" else f" _({c['notes'] or c['status']})_"
        lines.append(f"- {c['statement']}{dated} [C{c['id']}]{flag}")
    return "\n".join(lines)


def _pressures(matches: list[dict]) -> str:
    if not matches:
        return "_No pain-map signal found in the evidence._"
    groups: dict[str, list[dict]] = {}
    for m in matches:
        groups.setdefault(m["signal_id"], []).append(m)
    lines = []
    for group in groups.values():
        top = group[0]
        lines.append(f"- **{top['signal']}** → {top['pressure']} · confidence: {top['confidence_level']}")
        lines += [f"  - {m['statement']} [C{m['claim_id']}] · matched by {m['matched_by']}" for m in group[:MAX_EVIDENCE]]
        if len(group) > MAX_EVIDENCE:
            lines.append("  - also " + ", ".join(f"C{m['claim_id']}" for m in group[MAX_EVIDENCE:]))
    return "\n".join(lines)


def _angles(angles: list[dict]) -> str:
    if not angles:
        return "_No opening angle: nothing public points at a reason to call._"
    return "\n".join(
        f"- **{a['angle']}**, for the {a['persona']}. Rests on {', '.join(f'C{i}' for i in a['claim_ids'])}"
        + ("." if a["verified_ids"] else ", none of it verified, so no message is drafted from it.")
        for a in angles)


def _profile(conn: sqlite3.Connection, account_id: int) -> str:
    rows = conn.execute("SELECT field, value, source_url FROM profile_facts WHERE account_id = ? ORDER BY field",
                        (account_id,)).fetchall()
    return "".join(f"- {PROFILE_LABELS.get(r['field'], r['field'])}: {r['value'].replace('_', ' ')} ([source]({r['source_url']}))\n"
                   for r in rows)


def _audit(conn: sqlite3.Connection, account_id: int) -> str:
    claims = conn.execute("SELECT statement, status, notes FROM claims WHERE account_id = ? "
                          "AND status IN ('dropped', 'conflicted') ORDER BY id", (account_id,)).fetchall()
    pages = conn.execute("SELECT url, rejected_reason FROM sources WHERE account_id = ? "
                         "AND rejected_reason IS NOT NULL", (account_id,)).fetchall()
    lines = [f"- {c['status']}: {c['statement']} ({c['notes']})" for c in claims]
    lines += [f"- page not used: {p['url']} ({p['rejected_reason']})" for p in pages]
    return "\n".join(lines) or "_Nothing was dropped._"


def _references(claims: list[dict]) -> str:
    lines = []
    for c in claims:
        lines.append(f"- [C{c['id']}] {c['statement']}")
        for s in c["sources"]:
            quote = re.sub(r"\s+", " ", s["evidence_quote"])
            quote = quote if len(quote) <= QUOTE_CHARS else quote[:QUOTE_CHARS].rstrip() + "..."
            lines.append(f"  - \"{quote}\" {s['url']} · tier {s['tier']} · fetched {s['fetched_at'][:10]}")
    return "\n".join(lines) or "_No claims cited._"


def _link(conn: sqlite3.Connection, dossier_id: int, claim_ids, section: str) -> None:
    conn.executemany("INSERT OR IGNORE INTO dossier_claims (dossier_id, claim_id, section) VALUES (?, ?, ?)",
                     [(dossier_id, i, section) for i in claim_ids])


def render_dossier(conn: sqlite3.Connection, account_id: int, company: str, matches: list[dict],
                   include_unverified: bool = False, key_ids: set[int] | None = None) -> tuple[int, Path]:
    """Writes out/FILE-NN-slug.md and returns (dossier id, path).

    `key_ids` are the claims for the front page. The rest are listed under MORE FACTS."""
    today = date.today().isoformat()
    claims = load_claims(conn, account_id, include_unverified)
    recent = sorted((c for c in claims if c["category"] in ("news_event", "financial", "leadership") and _is_recent(c)),
                    key=lambda c: c["as_of_date"], reverse=True)
    recent_ids = {c["id"] for c in recent}
    of = lambda *cats: [c for c in claims if c["category"] in cats and c["id"] not in recent_ids]  # noqa: E731
    sections = {
        "profile": of("profile", "product", "financial", "leadership", "news_event", "risk_factor", "other"),
        "recent_developments": recent, "hiring_signals": of("hiring"),
        "competitive_context": of("competitive", "tech_stack"),
    }
    shown = set()
    for name, items in sections.items():
        sections[name] = [c for c in items if key_ids is None or c["id"] in key_ids][:None if key_ids else SECTION_LIMIT]
        shown |= {c["id"] for c in sections[name]}
    recent = sections["recent_developments"]
    more = [c for c in claims if c["id"] not in shown]
    angles = pressures.top_angles(matches)
    n_sources = conn.execute("SELECT COUNT(*) FROM sources WHERE account_id = ? AND rejected_reason IS NULL",
                             (account_id,)).fetchone()[0]
    n_verified = sum(c["status"] == "verified" for c in claims)
    number = f"FILE-{conn.execute('SELECT COUNT(*) FROM dossiers').fetchone()[0] + 1:02d}"

    markdown = f"""# {number} · {company}
`OPEN-SOURCE INTELLIGENCE` · `COMPILED: {today}` · `TEMPLATE v{config.TEMPLATE_VERSION}`
`{n_sources} sources · {n_verified} verified claims · {len(claims) - n_verified} flagged`

> Facts are as of {today}. Each statement carries a citation [Cn] that resolves to a
> quote and a URL under References. Flagged claims say why in italics.

---

## 01 · PROFILE
{_profile(conn, account_id)}{_bullets(sections['profile'], "No profile claims found.")}

## 02 · RECENT DEVELOPMENTS
{_bullets(recent, f"Nothing dated in the last {RECENT_DAYS} days.")}

## 03 · HIRING SIGNALS
{_bullets(sections['hiring_signals'], "No hiring claims found.")}

## 04 · LIKELY PRESSURES
{_pressures(matches)}

## 05 · COMPETITIVE CONTEXT
{_bullets(sections['competitive_context'], "Limited public footprint on tooling and competitors.")}

## 06 · OPENING ANGLES
{_angles(angles)}

## 07 · MORE FACTS
{_bullets(more, "Nothing further.")}

---

## REFERENCES
{_references(claims)}

## AUDIT TRAIL
{_audit(conn, account_id)}
"""
    config.OUT_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")
    path = config.OUT_DIR / f"{number}-{slug}.md"
    path.write_text(markdown, encoding="utf-8")

    dossier_id = conn.execute(
        "INSERT INTO dossiers (account_id, file_number, template_version, markdown) VALUES (?, ?, ?, ?)",
        (account_id, number, config.TEMPLATE_VERSION, markdown)).lastrowid
    for section in ("profile", "recent_developments", "hiring_signals", "competitive_context"):
        _link(conn, dossier_id, [c["id"] for c in sections[section]], section)
    _link(conn, dossier_id, [m["claim_id"] for m in matches], "likely_pressures")
    _link(conn, dossier_id, [i for a in angles for i in a["claim_ids"]], "opening_angles")
    conn.commit()
    return dossier_id, path
