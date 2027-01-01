"""Verify stage: decide each claim's status from its sources. No model call.

  no source left (the page changed or was dropped)            -> dropped
  disagrees with another claim about the same thing           -> conflicted, unless
      the other side is only news and this side is the company or a regulator
  stated outright by a tier 1/2 source, or by 2+ sites         -> verified
  otherwise (one news site, or an inference)                  -> single_source

Corroboration counts distinct websites, not pages: two pages of one newspaper are
one voice. Recomputed from scratch on every run, and every claim gets a note.
"""

from __future__ import annotations

import sqlite3
from itertools import combinations

from . import facts, net

INFERRED_BELOW = 0.8


def _load(conn: sqlite3.Connection, account_id: int) -> list[dict]:
    claims = [dict(r) for r in conn.execute(
        "SELECT id, statement, category, confidence, as_of_date FROM claims WHERE account_id = ?", (account_id,))]
    for c in claims:
        rows = conn.execute("SELECT s.tier, s.url FROM claim_sources cs JOIN sources s ON s.id = cs.source_id "
                            "WHERE cs.claim_id = ?", (c["id"],)).fetchall()
        c["tier"] = min((r["tier"] for r in rows), default=None)
        c["sites"] = {net.site_of(r["url"]) for r in rows}
    return claims


def _conflicts(claims: list[dict], company: str) -> dict[int, tuple[dict, bool]]:
    """claim id -> (the claim it disagrees with, whether this side still stands)."""
    found: dict[int, tuple[dict, bool]] = {}
    for a, b in combinations([c for c in claims if c["tier"]], 2):
        if a["category"] != b["category"] or not facts.contradicts(a["statement"], b["statement"], company):
            continue
        if a["as_of_date"] and b["as_of_date"] and a["as_of_date"] != b["as_of_date"]:
            continue  # different dates: a change over time, not a disagreement
        a_wins, b_wins = a["tier"] < 3 <= b["tier"], b["tier"] < 3 <= a["tier"]
        for me, other, wins in ((a, b, a_wins), (b, a, b_wins)):
            if me["id"] not in found or not wins:
                found[me["id"]] = (other, wins)
    return found


def verify_account(conn: sqlite3.Connection, account_id: int) -> dict[str, int]:
    company = conn.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()["name"]
    claims = _load(conn, account_id)
    conflicts = _conflicts(claims, company)

    counts: dict[str, int] = {}
    for c in claims:
        other, stands = conflicts.get(c["id"], (None, True))
        if not c["sites"]:
            status, note = "dropped", "no source supports this any more"
        elif other and not stands:
            status, note = "conflicted", f"disagrees with C{other['id']}: {other['statement']}"
        elif c["confidence"] < INFERRED_BELOW:
            status = "single_source"
            note = ("the date comes from elsewhere on the page, not from the quote" if c["confidence"] >= 0.7
                    else "inferred from the source, not stated in it")
        elif len(c["sites"]) >= 2:
            status, note = "verified", f"corroborated by {len(c['sites'])} independent sites"
        elif c["tier"] in (1, 2):
            status, note = "verified", {1: "stated by the company", 2: "stated in a regulatory filing"}[c["tier"]]
        else:
            status, note = "single_source", "one news source only"
        if other and stands:
            note += f"; kept over C{other['id']}, which only news supports"
        conn.execute("UPDATE claims SET status = ?, notes = ? WHERE id = ?", (status, note, c["id"]))
        counts[status] = counts.get(status, 0) + 1
    conn.commit()
    return counts
