"""Computed sections 04 LIKELY PRESSURES / 06 OPENING ANGLES: claims x icp.yaml pain_map.

Matching is deterministic keyword matching against claim statements, scoped by
each pain_map entry's `detect_in` list (matched against the claim's source
`source_type`) — no LLM call. Intentionally simple: Phase 1's guiding rule was
"thin is fine, don't pad" and that holds here too. A company with no keyword
hits shows "limited public footprint" rather than an invented pressure.

SIGNAL_KEYWORDS and PERSONA_BY_SIGNAL_IDX are index-aligned with icp.yaml's
pain_map list — if pain_map entries are reordered/added, update both.
"""

from __future__ import annotations

import sqlite3

import yaml

from . import config

SIGNAL_KEYWORDS = [
    ["ap clerk", "ap specialist", "accounts payable clerk", "accounts payable specialist"],
    ["controller", "head of revops", "vp finance", "vp of finance", "head of bizops"],
    ["international expansion", "new office", "new market", "new entity", "expands to", "opens office"],
    ["erp migration", "netsuite", "sage intacct", "erp"],
    ["internal control", "material weakness", "manual process", "sox"],
    ["marketplace", "creator", "publisher", "payout", "1099", "w-8", "seller"],
    ["funding round", "series a", "series b", "series c", "raises $", "headcount growth", "hypergrowth"],
]

PERSONA_BY_SIGNAL_IDX = [
    "AP Manager",
    "VP Finance / Controller",
    "CFO",
    "VP Finance / Controller",
    "CFO",
    "AP Manager",
    "CFO",
]


def _load_pain_map() -> list[dict]:
    data = yaml.safe_load(config.ICP_PATH.read_text(encoding="utf-8"))
    return data.get("pain_map", [])


def match_pressures(conn: sqlite3.Connection, account_id: int) -> list[dict]:
    """Returns [{claim_id, statement, category, signal, pressure, angle, persona, confidence_level}]."""
    pain_map = _load_pain_map()
    rows = conn.execute(
        """
        SELECT c.id, c.statement, c.category, c.confidence, s.source_type
        FROM claims c
        JOIN claim_sources cs ON cs.claim_id = c.id
        JOIN sources s ON s.id = cs.source_id
        WHERE c.account_id = ? AND c.status IN ('verified', 'single_source')
        """,
        (account_id,),
    ).fetchall()

    matches = []
    seen: set[tuple[int, int]] = set()
    for row in rows:
        text = row["statement"].lower()
        for idx, entry in enumerate(pain_map):
            if idx >= len(SIGNAL_KEYWORDS):
                continue
            if row["source_type"] not in entry.get("detect_in", []):
                continue
            hits = [kw for kw in SIGNAL_KEYWORDS[idx] if kw in text]
            if not hits:
                continue
            key = (row["id"], idx)
            if key in seen:
                continue
            seen.add(key)
            level = "high" if len(hits) > 1 or row["confidence"] >= 0.8 else "med"
            matches.append({
                "claim_id": row["id"],
                "statement": row["statement"],
                "category": row["category"],
                "signal": entry["signal"],
                "pressure": entry["pressure"],
                "angle": entry["angle"],
                "persona": PERSONA_BY_SIGNAL_IDX[idx] if idx < len(PERSONA_BY_SIGNAL_IDX) else "Finance leadership",
                "confidence_level": level,
            })
    return matches


def top_angles(matches: list[dict], limit: int = 3) -> list[dict]:
    """Dedupes matches by angle, ranks high > med > low, returns top `limit`."""
    order = {"high": 0, "med": 1, "low": 2}
    by_angle: dict[str, dict] = {}
    for m in sorted(matches, key=lambda x: order.get(x["confidence_level"], 3)):
        entry = by_angle.setdefault(
            m["angle"], {"angle": m["angle"], "persona": m["persona"], "pressure": m["pressure"], "claim_ids": []}
        )
        entry["claim_ids"].append(m["claim_id"])
    return list(by_angle.values())[:limit]
