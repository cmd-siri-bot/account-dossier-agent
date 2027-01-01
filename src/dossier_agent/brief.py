"""Picks the facts that belong on the front page.

A public company yields 150 checked claims. A rep reads about twenty. A model chooses
which, by claim id, and can neither reword nor add one. Everything it leaves out is
still in the dossier, under MORE FACTS, with its citation.
"""

from __future__ import annotations

import logging

from . import config, llm

logger = logging.getLogger("dossier_agent.brief")

MAX_KEY_CLAIMS = 24
SCHEMA = {
    "type": "object",
    "properties": {"claim_ids": {"type": "array", "items": {"type": "integer"}}},
    "required": ["claim_ids"],
    "additionalProperties": False,
}


def pick_key_claims(claims: list[dict], icp: dict, provider: str | None = None) -> set[int]:
    """Ids of the claims worth a rep's first two minutes. All of them when there are few."""
    ids = {c["id"] for c in claims}
    if len(ids) <= MAX_KEY_CLAIMS:
        return ids
    system = f"""You choose the facts for the front page of an account brief. The reader is a sales rep at a company \
that sells {icp['vendor']['category']}, with two minutes before first contact.

Return the ids of up to {MAX_KEY_CLAIMS} facts, most useful first. Cover: what the company does and who buys it, \
size, revenue and growth, locations, funding or ownership, finance leadership, what changed in the last year, \
finance and operations hiring, systems it runs on, and named competitors. When several facts say the same thing, \
take the one most recent and best sourced. Leave out product features, marketing claims and employee perks."""
    user = "Facts:\n" + "\n".join(
        f"- {c['id']}: {c['statement']} ({c['category']}; {c['as_of_date'] or 'undated'}; {c['status']})" for c in claims)
    result = llm.structured(system, user, SCHEMA, model=config.EXTRACT_MODEL, purpose="brief",
                            max_tokens=4_000, effort="medium", provider=provider)
    chosen = [i for i in dict.fromkeys(result["claim_ids"]) if i in ids]
    logger.info("front page: %d of %d claims", len(chosen[:MAX_KEY_CLAIMS]), len(ids))
    return set(chosen[:MAX_KEY_CLAIMS])
