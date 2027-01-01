"""Orchestrator: research -> fetch -> extract -> verify -> render -> outreach.

Plain function calls, no framework. `run()` is also the API the lead qualification
agent uses: it returns data, not only a file.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field

import yaml

from . import (brief, config, db, extractor, fetcher, icp as icp_module, llm, net, outreach, pressures,
               profile as profile_module, renderer, research, verifier)

logger = logging.getLogger("dossier_agent.pipeline")


class CompanyNotIdentified(ValueError):
    """Nobody could say which company this is. Better than a dossier on the wrong one."""


@dataclass
class DossierResult:
    company: str
    domain: str
    dossier_id: int
    path: str
    sources: int
    claims: dict[str, int]
    profile: dict[str, str]
    angles: list[dict]
    drafts: list[dict] = field(default_factory=list)
    cost_usd: float = 0.0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def _demo_companies() -> list[dict]:
    data = yaml.safe_load(config.DEMO_COMPANIES_PATH.read_text(encoding="utf-8"))
    return [e for group in ("public", "private") for e in data.get(group, [])]


def list_all_companies() -> list[str]:
    return [e["name"] for e in _demo_companies()]


def _known_domain(name: str | None) -> str | None:
    return next((e["domain"] for e in _demo_companies() if name and e["name"].lower() == name.strip().lower()), None)


def run(company: str | None = None, domain: str | None = None, *, context: str = "", refetch: bool = False,
        include_unverified: bool = False, provider: str | None = None, use_research: bool = True,
        channels: tuple[str, ...] = ("email", "linkedin"), budget_usd: float | None = None) -> DossierResult:
    """Builds a dossier for any company, given a name, a domain, or both."""
    if not company and not domain:
        raise ValueError("give a company name or a domain")
    provider = (provider or config.LLM_PROVIDER).lower()
    ledger = llm.reset_ledger(budget_usd)
    started = ledger.spent()
    icp = icp_module.load()
    domain = net.site_of(domain) if domain else _known_domain(company)
    warnings: list[str] = []
    conn = db.bootstrap()
    try:
        known = conn.execute("SELECT id, name FROM accounts WHERE lower(domain) = lower(?)", (domain or "",)).fetchone()
        # Sources alone are not enough: profile_company() stores a few without doing the full research.
        cached = bool(known) and not refetch and bool(fetcher.stored_sources(conn, known["id"])) and bool(
            conn.execute("SELECT 1 FROM dossiers WHERE account_id = ?", (known["id"],)).fetchone())

        finding = None
        if use_research and provider == "anthropic" and not cached:
            logger.info("=== RESEARCH: %s ===", company or domain)
            try:
                finding = research.investigate(company, domain, context, icp)
            except Exception as exc:
                logger.error("research agent failed, continuing with the fixed sources: %s", exc)
                warnings.append(f"research agent failed: {exc}")
        domain = domain or (finding or {}).get("domain")
        if not domain:
            raise CompanyNotIdentified(f"could not work out which company {company!r} is; pass its domain")
        name = company or (known["name"] if known else None) or (finding or {}).get("company_name") or domain
        account_id = db.get_or_create_account(conn, name, domain, icp_version=icp["schema_version"])
        name = conn.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()["name"]

        if cached:
            logger.info("using stored sources (--refetch to collect again)")
        else:
            logger.info("=== FETCH: %s (%s) ===", name, domain)
            fetcher.fetch_company(conn, account_id, name, domain, (finding or {}).get("us_ticker"),
                                  use_news_index=finding is None)
            if finding:
                fetcher.fetch_proposed(conn, account_id, name, domain, finding["sources"])
        sources = fetcher.stored_sources(conn, account_id)
        if not sources:
            warnings.append("no page could be fetched")

        logger.info("=== EXTRACT: %d source(s) ===", len(sources))
        identity = {"name": name, "domain": domain, "description": (finding or {}).get("description")}
        totals = extractor.extract_all(conn, account_id, sources, identity, provider)
        logger.info("%s", totals)
        if totals["failed"]:
            warnings.append(f"{totals['failed']} source(s) could not be read and will be retried next run")

        logger.info("=== VERIFY ===")
        counts = verifier.verify_account(conn, account_id)
        logger.info("%s", counts)

        logger.info("=== RENDER ===")
        try:
            profile = profile_module.build(conn, account_id, icp, provider)
        except Exception as exc:
            logger.error("profile failed: %s", exc)
            warnings.append(f"profile failed: {exc}")
            profile = {}
        matches = pressures.match_pressures(conn, account_id, icp, semantic=True, provider=provider)
        angles = pressures.top_angles(matches)
        try:
            key_ids = brief.pick_key_claims(
                renderer.load_claims(conn, account_id, include_unverified), icp, provider) or None
        except Exception as exc:
            logger.error("front page selection failed, using the first facts of each section: %s", exc)
            warnings.append(f"front page selection failed: {exc}")
            key_ids = None
        dossier_id, path = renderer.render_dossier(conn, account_id, name, matches, include_unverified, key_ids)
        logger.info("wrote %s", path)

        logger.info("=== OUTREACH ===")
        drafts = []
        for channel in channels:
            try:
                draft = outreach.draft_outreach(conn, dossier_id, angles, channel, provider)
            except Exception as exc:
                logger.error("%s draft failed: %s", channel, exc)
                warnings.append(f"{channel} draft failed: {exc}")
                continue
            if draft:
                drafts.append(draft)

        for a in angles:
            a["evidence"] = [dict(r) for r in conn.execute(
                "SELECT c.id, c.statement, c.status, MIN(s.url) AS url FROM claims c "
                "JOIN claim_sources cs ON cs.claim_id = c.id JOIN sources s ON s.id = cs.source_id "
                f"WHERE c.id IN ({','.join('?' * len(a['claim_ids']))}) GROUP BY c.id", a["claim_ids"])]
        cost = round(llm.ledger().spent() - started, 4)
        logger.info("model spend this run: $%.4f", cost)
        return DossierResult(name, domain, dossier_id, str(path), sum(not s["rejected_reason"] for s in
                             fetcher.stored_sources(conn, account_id)), counts, profile, angles, drafts, cost, warnings)
    finally:
        conn.close()


def draft_reply(dossier: DossierResult, lead: dict, provider: str | None = None) -> dict:
    """A checked reply to an inbound lead from this company. Counts against the same budget as the dossier."""
    conn = db.bootstrap()
    try:
        return outreach.draft_reply(conn, dossier.dossier_id, dossier.angles, lead, provider)
    finally:
        conn.close()


def profile_company(domain: str, name: str | None = None, context: str = "",
                    budget_usd: float | None = None) -> dict | None:
    """Only the checked firmographics for a company, no dossier and no drafts.

    Used to qualify a lead from a company nobody has on file. Returns {"company",
    "domain", "profile", "evidence", "cost_usd"}, or None when it cannot be identified."""
    ledger = llm.reset_ledger(budget_usd)
    started = ledger.spent()
    icp = icp_module.load()
    finding = research.investigate(name, domain, context, icp, max_sources=3)
    if not finding:
        return None
    conn = db.bootstrap()
    try:
        company, domain = finding["company_name"] or name or domain, finding["domain"]
        account_id = db.get_or_create_account(conn, company, domain, icp_version=icp["schema_version"])
        fetcher.fetch_site(conn, account_id, domain)
        fetcher.fetch_proposed(conn, account_id, company, domain, finding["sources"])
        identity = {"name": company, "domain": domain, "description": finding["description"]}
        extractor.extract_all(conn, account_id, fetcher.stored_sources(conn, account_id), identity)
        verifier.verify_account(conn, account_id)
        profile = profile_module.build(conn, account_id, icp)
        evidence = [dict(r) for r in conn.execute(
            "SELECT field, value, source_url, evidence_quote FROM profile_facts WHERE account_id = ?", (account_id,))]
        return {"company": company, "domain": domain, "description": finding["description"], "profile": profile,
                "evidence": evidence, "cost_usd": round(llm.ledger().spent() - started, 4)}
    finally:
        conn.close()


def run_bulk(**kwargs) -> list[dict]:
    """Runs every company in demo_companies.yaml. One failure does not stop the batch."""
    results = []
    for entry in _demo_companies():
        logger.info("----- %s -----", entry["name"])
        try:
            r = run(entry["name"], entry["domain"], **kwargs)
            results.append({"company": entry["name"], "status": "ok", "path": r.path, "cost_usd": r.cost_usd})
        except Exception as exc:
            logger.error("failed for %s: %s", entry["name"], exc)
            results.append({"company": entry["name"], "status": "failed", "error": str(exc)})
    return results
