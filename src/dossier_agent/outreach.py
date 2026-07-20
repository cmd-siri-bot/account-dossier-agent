"""Outreach node: drafts short outreach copy constrained to a dossier's top
Opening Angle, then checks every factual sentence traces back to one of its
claims.

Per dossier_template.md's own rule for section 06: "These claim IDs are the
ONLY facts the outreach node may use." The draft LLM call is instructed to
inline-cite every factual sentence as [Cn]; the checker is then fully
deterministic — no second LLM call, no semantic judgment call, matching the
same discipline as the evidence_quote substring check in extractor.py. It
verifies every [Cn] citation is in the allowed claim set (catches
hallucinated/out-of-scope citations) and flags any uncited sentence that
contains a digit, $, or % — the highest-risk shape for a fact stated without
grounding.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3

import yaml

from . import config, llm, pressures

logger = logging.getLogger("dossier_agent.outreach")

MAX_CLAIMS_IN_PROMPT = 8
CHANNEL_LIMITS = {"email": "under 130 words", "linkedin": "under 400 characters"}
CITATION_RE = re.compile(r"\[C(\d+)\]")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
FACT_SHAPED_RE = re.compile(r"[\$\d%]")


def _load_icp() -> dict:
    return yaml.safe_load(config.ICP_PATH.read_text(encoding="utf-8"))


def _system_prompt(channel: str) -> str:
    icp = _load_icp()
    product = icp.get("product", {})
    limit = CHANNEL_LIMITS.get(channel, "short")
    return f"""You are a sales development rep drafting a first-touch {channel} \
message for {product.get('name', 'our product')}: {product.get('one_liner', '').strip()}

Rules:
- Use ONLY the facts given below — every factual sentence about the target company \
MUST end with a citation like [C93] referencing the claim it came from. Never invent \
a fact, number, or name that isn't in the provided claims.
- Greetings, calls to action, and sign-offs don't need citations.
- Keep it {limit}. One clear call to action.
- Reference the named pressure/angle naturally — don't just restate it verbatim.
- Always call the draft_outreach tool exactly once with your result.
"""


def _build_user_content(persona: str, pressure: str, angle: str, claims: list[dict]) -> str:
    claim_lines = "\n".join(f"[C{c['id']}] {c['statement']}" for c in claims)
    return (
        f"Target persona: {persona}\n"
        f"Pressure: {pressure}\n"
        f"Angle: {angle}\n\n"
        f"Facts you may cite:\n{claim_lines}"
    )


def _check_draft(body: str, allowed_claim_ids: set[int]) -> dict:
    cited_ids = {int(m) for m in CITATION_RE.findall(body)}
    invalid_citations = sorted(cited_ids - allowed_claim_ids)

    sentences = SENTENCE_SPLIT_RE.split(body.strip())
    uncited_fact_shaped = [
        s for s in sentences if not CITATION_RE.search(s) and FACT_SHAPED_RE.search(s)
    ]

    passed = not invalid_citations and not uncited_fact_shaped
    return {
        "passed": passed,
        "report": {
            "cited_claim_ids": sorted(cited_ids),
            "invalid_citations": invalid_citations,
            "uncited_fact_shaped_sentences": uncited_fact_shaped,
        },
    }


def draft_outreach(
    conn: sqlite3.Connection, dossier_id: int, channel: str = "email",
    variant: int = 1, provider: str | None = None,
) -> dict | None:
    """Returns {draft_id, channel, body, checker_passed, checker_report}, or
    None if the dossier has no Opening Angles to draft from."""
    dossier_row = conn.execute(
        "SELECT account_id FROM dossiers WHERE id = ?", (dossier_id,)
    ).fetchone()
    if not dossier_row:
        raise ValueError(f"No dossier with id {dossier_id}")
    account_id = dossier_row["account_id"]

    matches = pressures.match_pressures(conn, account_id)
    angles = pressures.top_angles(matches)
    if not angles:
        logger.info("no opening angles for account %d — nothing to draft outreach from", account_id)
        return None

    top = angles[0]
    claim_ids = top["claim_ids"][:MAX_CLAIMS_IN_PROMPT]
    placeholders = ",".join("?" for _ in claim_ids)
    claims = [
        dict(row) for row in conn.execute(
            f"SELECT id, statement FROM claims WHERE id IN ({placeholders})", claim_ids
        ).fetchall()
    ]
    allowed_ids = {c["id"] for c in claims}

    system_prompt = _system_prompt(channel)
    user_content = _build_user_content(top["persona"], top["pressure"], top["angle"], claims)
    body = llm.draft_outreach_raw(system_prompt, user_content, provider=provider)
    if not body.strip():
        logger.warning("outreach draft came back empty for dossier %d (%s)", dossier_id, channel)
        return None

    check = _check_draft(body, allowed_ids)

    cur = conn.execute(
        """
        INSERT INTO outreach_drafts (dossier_id, channel, variant, body, checker_passed, checker_report)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (dossier_id, channel, variant, body, int(check["passed"]), json.dumps(check["report"])),
    )
    conn.commit()
    draft_id = cur.lastrowid

    logger.info(
        "drafted %s outreach (variant %d, draft #%d) for dossier %d — checker %s",
        channel, variant, draft_id, dossier_id, "PASSED" if check["passed"] else "FAILED",
    )
    if not check["passed"]:
        logger.warning("outreach checker violations: %s", check["report"])

    return {
        "draft_id": draft_id,
        "channel": channel,
        "body": body,
        "checker_passed": check["passed"],
        "checker_report": check["report"],
    }
