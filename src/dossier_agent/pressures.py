"""Sections 04 LIKELY PRESSURES and 06 OPENING ANGLES: claims x the pain map in icp.yaml.

Two passes:
  1. Patterns. Each pain_map entry carries word-bounded regexes and, where it
     matters, a minimum count ("2+ AP clerks"). Free, repeatable, runs first.
  2. Meaning. A model reads the remaining claims against the same entries, to catch
     a CFO describing manual work in their own words. It may only link an existing
     claim to an existing signal. Code checks both, and a link made this way is never
     ranked "high".
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import date

from . import config, facts, icp as icp_module, llm

logger = logging.getLogger("dossier_agent.pressures")

LEVELS = {"high": 0, "med": 1, "low": 2}


def _usable_claims(conn: sqlite3.Connection, account_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT c.id, c.statement, c.category, c.status, c.as_of_date, GROUP_CONCAT(DISTINCT s.source_type) AS types
        FROM claims c JOIN claim_sources cs ON cs.claim_id = c.id JOIN sources s ON s.id = cs.source_id
        WHERE c.account_id = ? AND c.status IN ('verified', 'single_source') GROUP BY c.id ORDER BY c.id
        """, (account_id,)).fetchall()
    return [{**dict(r), "types": set(r["types"].split(","))} for r in rows]


def _count(statement: str) -> int:
    """How many roles a hiring claim is about. One when it does not say."""
    plain = [n.value for n in facts.numbers(statement) if n.kind == "plain" and n.value < 1000]
    return int(min(plain)) if plain else 1


def _level(claim: dict, entry: dict, best: str) -> str | None:
    """`best` adjusted for age, or None when the fact is too old to be a reason to call now."""
    limit = entry.get("max_age_days")
    if not limit or "careers" in claim["types"]:
        return best
    try:
        age = (date.today() - date.fromisoformat((claim["as_of_date"] or "")[:10])).days
    except ValueError:
        return "low"
    return best if age <= limit else None


def _match(claim: dict, entry: dict, level: str, how: str, priority: int) -> dict:
    return {
        "claim_id": claim["id"], "statement": claim["statement"], "category": claim["category"],
        "status": claim["status"], "signal_id": entry["id"], "signal": entry["signal"],
        "pressure": entry["pressure"], "angle": entry["angle"], "persona": entry["persona"],
        "confidence_level": level, "matched_by": how, "priority": priority,
    }


def match_patterns(claims: list[dict], icp: dict) -> list[dict]:
    matches = []
    for priority, entry in enumerate(icp["pain_map"]):
        regexes = [re.compile(p, re.I) for p in entry["patterns"]]
        hits = [c for c in claims if c["types"] & set(entry["detect_in"])
                and any(r.search(c["statement"]) for r in regexes)]
        need = entry.get("min_count", 1)
        if need > 1:
            # Job boards give both a department summary and one claim per title. Count the titles.
            titled = [c for c in hits if re.search(r'open "[^"]+" roles?', c["statement"])]
            hits = titled or hits
            if sum(_count(c["statement"]) for c in hits) < need:
                continue
        for c in hits:
            level = _level(c, entry, "high" if c["status"] == "verified" else "med")
            if level:
                matches.append(_match(c, entry, level, "pattern", priority))
    return matches


SEMANTIC_SCHEMA = {
    "type": "object",
    "properties": {"links": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "claim_id": {"type": "integer"},
            "reason": {"type": "string"},
            "signal_id": {"type": "string"},
        },
        "required": ["claim_id", "reason", "signal_id"],
        "additionalProperties": False,
    }}},
    "required": ["links"],
    "additionalProperties": False,
}

SEMANTIC_PROMPT = """You match facts about a company to sales signals.

Link a fact to a signal only when the fact, read on its own, is evidence that the signal is true of this \
company now. Sharing a topic is not enough: a company that sells to marketplaces is not a marketplace, and \
hiring a salesperson in Paris is not opening a country. Most facts match nothing. An empty list is a normal \
answer. For each link, give the reason in one short sentence."""


def match_meaning(claims: list[dict], icp: dict, already: set[tuple[int, str]], provider: str | None = None) -> list[dict]:
    if not claims:
        return []
    entries = {e["id"]: e for e in icp["pain_map"]}
    by_id = {c["id"]: c for c in claims}
    user = (
        "Signals:\n" + "\n".join(f"- {e['id']}: {e['signal']}" for e in entries.values())
        + "\n\nFacts:\n" + "\n".join(f"- {c['id']}: {c['statement']}" for c in claims)
    )
    result = llm.structured(SEMANTIC_PROMPT, user, SEMANTIC_SCHEMA, model=config.WRITE_MODEL,
                            purpose="signals", max_tokens=4_000, provider=provider)
    matches = []
    for link in result["links"]:
        claim, entry = by_id.get(link["claim_id"]), entries.get(link["signal_id"])
        if not claim or not entry or (claim["id"], entry["id"]) in already:
            continue
        if entry.get("min_count", 1) > 1 and _count(claim["statement"]) < entry["min_count"]:
            continue  # the count rule holds no matter who found the match
        level = _level(claim, entry, "med" if claim["status"] == "verified" else "low")
        if level:
            already.add((claim["id"], entry["id"]))
            matches.append(_match(claim, entry, level, "meaning", list(entries).index(entry["id"])))
    return matches


def match_pressures(conn: sqlite3.Connection, account_id: int, icp: dict | None = None,
                    semantic: bool = False, provider: str | None = None) -> list[dict]:
    icp = icp or icp_module.load()
    claims = _usable_claims(conn, account_id)
    matches = match_patterns(claims, icp)
    if semantic:
        seen = {(m["claim_id"], m["signal_id"]) for m in matches}
        try:
            matches += match_meaning(claims, icp, seen, provider)
        except Exception as exc:  # patterns alone are a valid result
            logger.error("meaning pass failed, keeping pattern matches only: %s", exc)
    return sorted(matches, key=lambda m: (LEVELS[m["confidence_level"]], m["claim_id"]))


def top_angles(matches: list[dict], limit: int = 3) -> list[dict]:
    """One entry per signal, best evidence first. Ties go to the order of the pain map, not to whichever
    signal was mentioned most: one open AP Manager role is a better reason to call than four funding stories."""
    by_signal: dict[str, dict] = {}
    for m in sorted(matches, key=lambda m: LEVELS[m["confidence_level"]]):
        entry = by_signal.setdefault(m["signal_id"], {
            k: m[k] for k in ("signal_id", "signal", "angle", "persona", "pressure", "confidence_level", "priority")
        } | {"claim_ids": [], "verified_ids": []})
        if m["claim_id"] not in entry["claim_ids"]:
            entry["claim_ids"].append(m["claim_id"])
            if m["status"] == "verified":
                entry["verified_ids"].append(m["claim_id"])
    ranked = sorted(by_signal.values(), key=lambda a: (
        LEVELS[a["confidence_level"]], not a["verified_ids"], a["priority"]))
    return ranked[:limit]
