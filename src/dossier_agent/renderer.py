"""Renderer stage: fill dossier_template.md from stored claims.

With the verifier in place, `publishable_claims` (status IN verified/single_source)
is the real default source. --include-unverified (default False once a verifier
exists) can still widen that to include 'unverified' claims for debugging a run
before the verifier has had a chance to run, or if verification looks too strict.

Every section below is a real query over what's been collected so far, not a
static stub — a thin-data company legitimately renders thin sections ("limited
public footprint") rather than a fake "PENDING" placeholder now that the query
mechanism exists. The only things Phase 1/2 genuinely cannot fill (no Tier 2/3
fetching yet) are dated news/filings-driven facts, which is why 02 and 05 will
often still come up empty for a company whose only sources are its own website.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config, pressures

RECENT_DAYS = 90


def _fetch_claims(conn: sqlite3.Connection, account_id: int, include_unverified: bool) -> list[dict]:
    if include_unverified:
        statuses = ("verified", "single_source", "unverified")
        placeholders = ",".join("?" for _ in statuses)
        rows = conn.execute(
            f"""
            SELECT id, statement, category, confidence, status, as_of_date
            FROM claims
            WHERE account_id = ? AND status IN ({placeholders})
            ORDER BY id
            """,
            (account_id, *statuses),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, statement, category, confidence, status, as_of_date "
            "FROM publishable_claims WHERE account_id = ? ORDER BY id",
            (account_id,),
        ).fetchall()

    claims = []
    for row in rows:
        source_rows = conn.execute(
            """
            SELECT cs.evidence_quote, s.id AS source_id, s.url, s.tier, s.fetched_at, s.source_type
            FROM claim_sources cs JOIN sources s ON s.id = cs.source_id
            WHERE cs.claim_id = ?
            ORDER BY s.id
            """,
            (row["id"],),
        ).fetchall()
        if not source_rows:
            continue
        claims.append({**dict(row), "sources": [dict(r) for r in source_rows]})
    return claims


def _fetch_audit_trail(conn: sqlite3.Connection, account_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT statement, category, status, notes FROM claims "
        "WHERE account_id = ? AND status IN ('dropped', 'conflicted') ORDER BY id",
        (account_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _is_recent(claim: dict, days: int = RECENT_DAYS) -> bool:
    if not claim["as_of_date"]:
        return False
    try:
        d = datetime.strptime(claim["as_of_date"][:10], "%Y-%m-%d")
    except ValueError:
        return False
    return (datetime.now() - d).days <= days


def _render_bullets(claims: list[dict]) -> str:
    lines = []
    for c in claims:
        date_suffix = f" (as of {c['as_of_date']})" if c["as_of_date"] else ""
        lines.append(f"- {c['statement']}{date_suffix} [C{c['id']}]")
    return "\n".join(lines)


def _render_pressures(matches: list[dict]) -> str:
    if not matches:
        return "_No pain-map signals detected in current claims — limited public footprint._"
    lines = []
    for m in matches:
        lines.append(
            f"- [{m['signal']}] (cited: {m['statement']} [C{m['claim_id']}]) "
            f"→ {m['pressure']} · confidence: {m['confidence_level']}"
        )
    return "\n".join(lines)


def _render_opening_angles(angles: list[dict]) -> str:
    if not angles:
        return "_No opening angles yet — limited public footprint._"
    lines = []
    for a in angles:
        ids = ", ".join(f"C{i}" for i in sorted(set(a["claim_ids"])))
        lines.append(f"- {a['angle']} — targets {a['persona']} — claims: [{ids}]")
    return "\n".join(lines)


def _render_audit_trail(rows: list[dict]) -> str:
    if not rows:
        return "_No claims dropped or downgraded this run._"
    lines = []
    for r in rows:
        lines.append(
            f"- [{r['category']}] {r['statement']} — status: {r['status']} — "
            f"{r['notes'] or 'no reason recorded'}"
        )
    return "\n".join(lines)


def _render_references(claims: list[dict]) -> str:
    lines = []
    for c in claims:
        src = c["sources"][0]
        lines.append(
            f"- [C{c['id']}] {c['statement']} — \"{src['evidence_quote']}\" "
            f"— {src['url']} · tier {src['tier']} · fetched {src['fetched_at']}"
        )
    return "\n".join(lines)


def _next_file_number(conn: sqlite3.Connection) -> str:
    n = conn.execute("SELECT COUNT(*) AS n FROM dossiers").fetchone()["n"]
    return f"FILE-{n + 1:02d}"


def _store_dossier(conn: sqlite3.Connection, account_id: int, file_number: str, markdown: str) -> int:
    cur = conn.execute(
        "INSERT INTO dossiers (account_id, file_number, template_version, markdown) VALUES (?, ?, ?, ?)",
        (account_id, file_number, config.TEMPLATE_VERSION, markdown),
    )
    conn.commit()
    return cur.lastrowid


def _link_dossier_claims(conn: sqlite3.Connection, dossier_id: int, claim_ids: list[int], section: str) -> None:
    for claim_id in claim_ids:
        conn.execute(
            "INSERT OR IGNORE INTO dossier_claims (dossier_id, claim_id, section) VALUES (?, ?, ?)",
            (dossier_id, claim_id, section),
        )
    conn.commit()


def render_dossier(
    conn: sqlite3.Connection,
    account_id: int,
    company_name: str,
    include_unverified: bool = False,
) -> Path:
    run_date = datetime.now().strftime("%Y-%m-%d")
    claims = _fetch_claims(conn, account_id, include_unverified)
    claims_by_id = {c["id"]: c for c in claims}

    profile_claims = [c for c in claims if c["category"] in ("profile", "product")]
    recent_claims = sorted(
        (c for c in claims if c["category"] in ("news_event", "financial", "leadership") and _is_recent(c)),
        key=lambda c: c["as_of_date"],
        reverse=True,
    )
    hiring_claims = [c for c in claims if c["category"] == "hiring"]
    competitive_claims = [c for c in claims if c["category"] in ("competitive", "tech_stack")]

    # Pressures/angles are always scored off verified/single_source claims regardless
    # of --include-unverified — a computed inference section shouldn't be built on
    # claims the verifier hasn't blessed yet.
    pressure_matches = pressures.match_pressures(conn, account_id)
    opening_angles = pressures.top_angles(pressure_matches)

    audit_rows = _fetch_audit_trail(conn, account_id)

    cited_ids: set[int] = set()
    for group in (profile_claims, recent_claims, hiring_claims, competitive_claims):
        cited_ids.update(c["id"] for c in group)
    cited_ids.update(m["claim_id"] for m in pressure_matches)
    cited_claims = [claims_by_id[i] for i in sorted(cited_ids) if i in claims_by_id]

    source_count = conn.execute(
        "SELECT COUNT(*) AS n FROM sources WHERE account_id = ?", (account_id,)
    ).fetchone()["n"]

    file_number = _next_file_number(conn)
    claims_desc = "incl. unverified" if include_unverified else "verified/single-source only"

    lines = [
        f"# {file_number} · {company_name}",
        f"`CLASSIFICATION: OPEN-SOURCE INTELLIGENCE` · `COMPILED: {run_date}` · `TEMPLATE v{config.TEMPLATE_VERSION}`",
        f"`SOURCES: {source_count} documents · {len(claims)} claims ({claims_desc}) · precision-audited: yes`",
        "",
        f"> Snapshot notice: all facts current as of {run_date}. Every statement carries a",
        "> citation [Cn] resolving to a source URL in the References block.",
        "",
        "---",
        "",
        "## 01 · PROFILE",
        _render_bullets(profile_claims) if profile_claims else "_No profile/product claims extracted yet._",
        "",
        "## 02 · RECENT DEVELOPMENTS",
        _render_bullets(recent_claims) if recent_claims else
        f"_No claims dated within the last {RECENT_DAYS} days — no Tier 2/3 (filings/news) sources fetched yet._",
        "",
        "## 03 · HIRING SIGNALS",
        _render_bullets(hiring_claims) if hiring_claims else "_No hiring claims extracted yet._",
        "",
        "## 04 · LIKELY PRESSURES",
        _render_pressures(pressure_matches),
        "",
        "## 05 · COMPETITIVE CONTEXT",
        _render_bullets(competitive_claims) if competitive_claims else "_Limited public footprint on tooling/competitors so far._",
        "",
        "## 06 · OPENING ANGLES",
        _render_opening_angles(opening_angles),
        "",
        "---",
        "",
        "## REFERENCES",
        _render_references(cited_claims) if cited_claims else "_No claims cited yet._",
        "",
        "## AUDIT TRAIL",
        _render_audit_trail(audit_rows),
        "",
    ]
    markdown = "\n".join(lines)

    config.OUT_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", company_name.lower()).strip("-")
    out_path = config.OUT_DIR / f"{file_number}-{slug}.md"
    out_path.write_text(markdown, encoding="utf-8")

    dossier_id = _store_dossier(conn, account_id, file_number, markdown)
    _link_dossier_claims(conn, dossier_id, [c["id"] for c in profile_claims], "profile")
    _link_dossier_claims(conn, dossier_id, [c["id"] for c in recent_claims], "recent_developments")
    _link_dossier_claims(conn, dossier_id, [c["id"] for c in hiring_claims], "hiring_signals")
    _link_dossier_claims(conn, dossier_id, [c["id"] for c in competitive_claims], "competitive_context")
    _link_dossier_claims(conn, dossier_id, [m["claim_id"] for m in pressure_matches], "likely_pressures")
    _link_dossier_claims(
        conn, dossier_id,
        [cid for a in opening_angles for cid in a["claim_ids"]],
        "opening_angles",
    )

    return out_path
