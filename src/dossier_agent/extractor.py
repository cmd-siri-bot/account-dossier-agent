"""Extractor stage: one LLM tool-call per source, claims validated against raw_text.

Near-duplicate claims (same account + category, similar statement) from a
different source are merged into the existing claim via a second
claim_sources row instead of creating a new claims row. This is what lets the
verifier's "corroborated by 2+ sources" rule ever fire — without it, every
claim would forever have exactly one source since each source is extracted
independently.

store_claim() is the shared insert-or-merge primitive: ats.py calls it too,
for structured job-board data that's synthesized directly without an LLM call.
"""

from __future__ import annotations

import difflib
import logging
import sqlite3

from . import llm

logger = logging.getLogger("dossier_agent.extractor")

CATEGORIES = llm.CATEGORIES
SIMILARITY_THRESHOLD = 0.82


def find_similar_claim(conn: sqlite3.Connection, account_id: int, category: str, statement: str) -> int | None:
    rows = conn.execute(
        "SELECT id, statement FROM claims WHERE account_id = ? AND category = ? AND status != 'dropped'",
        (account_id, category),
    ).fetchall()
    target = statement.strip().lower()
    for row in rows:
        ratio = difflib.SequenceMatcher(None, target, row["statement"].strip().lower()).ratio()
        if ratio >= SIMILARITY_THRESHOLD:
            return row["id"]
    return None


def store_claim(
    conn: sqlite3.Connection,
    account_id: int,
    source_id: int,
    category: str,
    statement: str,
    confidence: float,
    evidence_quote: str,
    as_of_date: str | None = None,
) -> str:
    """Inserts a new claim, or merges into a near-duplicate as a second corroborating
    source. Returns 'stored' or 'merged'."""
    confidence = max(0.0, min(1.0, float(confidence)))

    existing_claim_id = find_similar_claim(conn, account_id, category, statement)
    if existing_claim_id is not None:
        already_linked = conn.execute(
            "SELECT 1 FROM claim_sources WHERE claim_id = ? AND source_id = ?",
            (existing_claim_id, source_id),
        ).fetchone()
        if not already_linked:
            conn.execute(
                "INSERT INTO claim_sources (claim_id, source_id, evidence_quote) VALUES (?, ?, ?)",
                (existing_claim_id, source_id, evidence_quote),
            )
        return "merged"

    cur = conn.execute(
        """
        INSERT INTO claims (account_id, statement, category, confidence, status, as_of_date)
        VALUES (?, ?, ?, ?, 'unverified', ?)
        """,
        (account_id, statement, category, confidence, as_of_date),
    )
    claim_id = cur.lastrowid
    conn.execute(
        "INSERT INTO claim_sources (claim_id, source_id, evidence_quote) VALUES (?, ?, ?)",
        (claim_id, source_id, evidence_quote),
    )
    return "stored"


def extract_for_source(
    conn: sqlite3.Connection, account_id: int, source: dict, provider: str | None = None
) -> dict:
    """Runs one LLM call for `source`, validates evidence quotes, writes claims + claim_sources."""
    published_date = source.get("published_date")
    raw_claims = llm.extract_claims_raw(
        source["source_type"], source["url"], source["raw_text"],
        provider=provider, published_date=published_date,
    )

    stored, merged, rejected = 0, 0, 0
    for raw in raw_claims:
        statement = (raw.get("statement") or "").strip()
        category = raw.get("category")
        confidence = raw.get("confidence")
        evidence_quote = (raw.get("evidence_quote") or "").strip()
        # Fall back to the source's actual published date (e.g. an RSS entry's
        # pubDate) if the model didn't infer one from the prose itself —
        # deterministic and more trustworthy than an LLM guess.
        as_of_date = raw.get("as_of_date") or published_date

        if not statement or category not in CATEGORIES or confidence is None or not evidence_quote:
            print(f"REJECTED (malformed) from {source['url']}: {raw!r}")
            rejected += 1
            continue

        if evidence_quote not in source["raw_text"]:
            print(
                f"REJECTED (quote not verbatim) from {source['url']}: "
                f"statement={statement!r} quote={evidence_quote!r}"
            )
            rejected += 1
            continue

        outcome = store_claim(
            conn, account_id, source["source_id"], category, statement, confidence, evidence_quote, as_of_date
        )
        if outcome == "merged":
            merged += 1
        else:
            stored += 1

    conn.commit()
    logger.info(
        "extracted %d new claim(s), merged %d as corroboration, rejected %d from %s",
        stored, merged, rejected, source["url"],
    )
    return {"stored": stored, "merged": merged, "rejected": rejected}
