"""Verifier stage: mutate claim status/notes based on source corroboration.

Rules (mirror the comments in schema.sql):
  - 2+ distinct sources linked to a claim         -> verified
  - exactly 1 source, tier 1 or 2                 -> verified
  - exactly 1 source, tier 3 only                 -> single_source
  - confidence below MIN_CONFIDENCE               -> dropped
  - no linked sources (shouldn't happen)          -> dropped

Recomputed for every claim on every run, so it's idempotent and reflects the
current source set after a --refetch. Every claim gets a `notes` explanation,
not just downgrades, since that's cheap and makes the audit trail legible.

No semantic conflict detection yet: `conflicted` is defined in the schema but
this pass never assigns it — that needs comparing *different* claims about the
same fact for disagreement, which is a fuzzier problem than corroboration
counting. Left for a future iteration.
"""

from __future__ import annotations

import sqlite3

MIN_CONFIDENCE = 0.3


def verify_account(conn: sqlite3.Connection, account_id: int) -> dict:
    claims = conn.execute(
        "SELECT id, confidence FROM claims WHERE account_id = ?", (account_id,)
    ).fetchall()

    counts: dict[str, int] = {}
    for claim in claims:
        claim_id = claim["id"]
        source_rows = conn.execute(
            """
            SELECT s.tier FROM claim_sources cs
            JOIN sources s ON s.id = cs.source_id
            WHERE cs.claim_id = ?
            """,
            (claim_id,),
        ).fetchall()
        source_count = len(source_rows)
        best_tier = min((r["tier"] for r in source_rows), default=None)

        if source_count == 0:
            new_status, note = "dropped", "no linked sources"
        elif claim["confidence"] < MIN_CONFIDENCE:
            new_status, note = "dropped", f"confidence {claim['confidence']:.2f} below threshold {MIN_CONFIDENCE}"
        elif source_count >= 2:
            new_status, note = "verified", f"corroborated by {source_count} sources"
        elif best_tier in (1, 2):
            new_status, note = "verified", f"single tier-{best_tier} source"
        else:
            new_status, note = "single_source", "single tier-3 source only"

        conn.execute(
            "UPDATE claims SET status = ?, notes = ? WHERE id = ?",
            (new_status, note, claim_id),
        )
        counts[new_status] = counts.get(new_status, 0) + 1

    conn.commit()
    return counts
