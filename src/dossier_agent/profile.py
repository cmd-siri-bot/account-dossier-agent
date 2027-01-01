"""Firmographic profile: a few fixed fields, each resting on a claim that already passed.

A model maps claims to fields ("based in San Francisco" -> hq_country US). It sees
only stored claims, must name the one it used, and code checks the value. This is
what the lead qualification agent scores an unknown company on, so a field nobody can
prove is left out rather than guessed.
"""

from __future__ import annotations

import logging
import re
import sqlite3

from . import config, facts, icp as icp_module, llm

logger = logging.getLogger("dossier_agent.profile")

FIELDS = ["employees", "hq_country", "funding_stage", "industry", "competes_with_us"]
SCHEMA = {
    "type": "object",
    "properties": {"profile": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "claim_id": {"type": "integer"},
            "value": {"type": "string"},
            "field": {"type": "string", "enum": FIELDS},
        },
        "required": ["claim_id", "value", "field"],
        "additionalProperties": False,
    }}},
    "required": ["profile"],
    "additionalProperties": False,
}


def _system(icp: dict) -> str:
    return f"""You fill in a company profile from a list of facts. For each field, give the value and the id of the \
one fact that best proves it. Use the most recent fact when several apply. Leave out a field that no fact proves: \
a wrong value misroutes a real lead, a missing one does not.

- employees: the current total headcount, as written in the fact. Not customers, and not one team or office.
- hq_country: ISO 3166 two-letter code of the headquarters (UK for the United Kingdom).
- funding_stage: one of {", ".join(icp_module.funding_stages(icp))}. "public" needs a listing or a stock \
exchange filing. Use series_d_plus for any round from Series D on, and bootstrapped_established only if a fact says so.
- industry: what the company sells, as one of {", ".join(icp_module.industries(icp))}, other. A company that makes \
software is software_saas even when its customers are in another industry on the list, unless the list has a \
closer match for the software itself.
- competes_with_us: "yes" only if it sells {icp['vendor']['category']} software itself, otherwise "no"."""


def check(item: dict, claim: dict | None, icp: dict) -> str | None:
    """Why this value cannot be used, or None when it passes."""
    value = item["value"].strip()
    allowed = {"funding_stage": icp_module.funding_stages(icp), "industry": [*icp_module.industries(icp), "other"],
               "competes_with_us": ["yes", "no"]}.get(item["field"])
    if claim is None:
        return "no such claim"
    if allowed and value not in allowed:
        return "not an allowed value"
    if item["field"] == "hq_country" and not re.fullmatch(r"[A-Z]{2}", value):
        return "not a country code"
    if item["field"] == "employees":
        if employee_estimate(value) is None or facts.unsupported_numbers(value, claim["statement"]):
            return "number not in the claim"
        if not re.search(r"employ|people|staff|team|headcount|workforce", claim["statement"], re.I):
            return "the claim is not about headcount"
    return None


def build(conn: sqlite3.Connection, account_id: int, icp: dict | None = None,
          provider: str | None = None) -> dict[str, str]:
    """Recomputes the profile from the current claims and stores it."""
    icp = icp or icp_module.load()
    claims = {r["id"]: dict(r) for r in conn.execute(
        """
        SELECT c.id, c.statement, c.as_of_date, c.status, s.url, cs.evidence_quote, MIN(s.tier)
        FROM claims c JOIN claim_sources cs ON cs.claim_id = c.id JOIN sources s ON s.id = cs.source_id
        WHERE c.account_id = ? AND c.status IN ('verified', 'single_source') GROUP BY c.id ORDER BY c.id
        """, (account_id,))}
    conn.execute("DELETE FROM profile_facts WHERE account_id = ?", (account_id,))
    kept: dict[str, str] = {}
    if claims:
        user = "Facts:\n" + "\n".join(
            f"- {c['id']}: {c['statement']} ({c['as_of_date'] or 'undated'}; {c['status']})" for c in claims.values())
        result = llm.structured(_system(icp), user, SCHEMA, model=config.EXTRACT_MODEL, purpose="profile",
                                max_tokens=4_000, effort="medium", provider=provider)
        for item in result["profile"]:
            claim = claims.get(item["claim_id"])
            problem = "already set" if item["field"] in kept else check(item, claim, icp)
            if problem:
                logger.info("profile %s=%r not used: %s", item["field"], item["value"], problem)
                continue
            kept[item["field"]] = item["value"].strip()
            conn.execute(
                "INSERT INTO profile_facts (account_id, field, value, source_url, evidence_quote) VALUES (?, ?, ?, ?, ?)",
                (account_id, item["field"], kept[item["field"]], claim["url"], claim["evidence_quote"]))
    conn.commit()
    return kept


def employee_estimate(value: str | None) -> int | None:
    """Midpoint of a range, or the number itself: "201-500" -> 350, "1,200+" -> 1200."""
    found = sorted(n.value for n in facts.numbers(value or "", words=False) if n.kind == "plain")
    return round((found[0] + found[-1]) / 2) if found else None
