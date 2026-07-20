"""Fixed orchestrator: scout -> extract -> store -> render. Plain function calls, no framework."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from . import ats, config, db, extractor, fetcher, outreach, renderer, verifier

logger = logging.getLogger("dossier_agent.pipeline")


def _load_demo_company(name: str) -> dict:
    data = yaml.safe_load(config.DEMO_COMPANIES_PATH.read_text(encoding="utf-8"))
    for group in ("public", "private"):
        for entry in data.get(group, []):
            if entry["name"].strip().lower() == name.strip().lower():
                entry = dict(entry)
                entry["filings_jurisdiction"] = entry.get("filings", "NONE")
                return entry
    raise ValueError(
        f"{name!r} not found in demo_companies.yaml — Phase 1 only supports the companies listed there."
    )


def _load_icp_version() -> str:
    data = yaml.safe_load(config.ICP_PATH.read_text(encoding="utf-8"))
    return str(data.get("version", "unknown"))


def list_all_companies() -> list[str]:
    data = yaml.safe_load(config.DEMO_COMPANIES_PATH.read_text(encoding="utf-8"))
    return [entry["name"] for group in ("public", "private") for entry in data.get(group, [])]


def run(
    company_name: str,
    refetch: bool = False,
    include_unverified: bool = False,
    provider: str | None = None,
) -> Path:
    company = _load_demo_company(company_name)
    icp_version = _load_icp_version()

    logger.info("=== SCOUT: %s (%s) ===", company["name"], company["domain"])
    conn = db.bootstrap()
    account_id = db.get_or_create_account(
        conn,
        company["name"],
        company["domain"],
        filings_jurisdiction=company.get("filings_jurisdiction", "NONE"),
        icp_version=icp_version,
    )

    sources = fetcher.fetch_sources(conn, account_id, company["domain"], company["name"], refetch=refetch)
    if not sources:
        logger.warning("no sources fetched — dossier will be nearly empty")

    to_extract = [s for s in sources if s["needs_extraction"]]
    logger.info(
        "=== EXTRACT: %d of %d source(s) need extraction (provider=%s) ===",
        len(to_extract), len(sources), provider or config.LLM_PROVIDER,
    )
    if to_extract:
        for source in to_extract:
            ats_match = ats.is_ats_board_url(source["url"])
            try:
                if ats_match:
                    platform, token = ats_match
                    jobs = ats.fetch_jobs(platform, token)
                    n = ats.synthesize_claims(conn, account_id, source["source_id"], jobs)
                    logger.info("synthesized %d department-level hiring claim(s) from %s job board", n, platform)
                else:
                    extractor.extract_for_source(conn, account_id, source, provider=provider)
            except Exception as exc:
                logger.error("extraction failed for %s, skipping this source: %s", source["url"], exc)
    else:
        logger.info("nothing to extract — all sources cached and unchanged")

    logger.info("=== STORE: claims by category ===")
    rows = conn.execute(
        "SELECT category, COUNT(*) AS n FROM claims WHERE account_id = ? GROUP BY category ORDER BY n DESC",
        (account_id,),
    ).fetchall()
    for row in rows:
        logger.info("  %-14s %d", row["category"], row["n"])
    if not rows:
        logger.info("  (no claims stored yet)")

    logger.info("=== VERIFY ===")
    status_counts = verifier.verify_account(conn, account_id)
    for status, n in sorted(status_counts.items()):
        logger.info("  %-14s %d", status, n)

    logger.info("=== RENDER ===")
    out_path = renderer.render_dossier(
        conn, account_id, company["name"], include_unverified=include_unverified
    )
    logger.info("wrote dossier to %s", out_path)

    dossier_id = conn.execute(
        "SELECT id FROM dossiers WHERE account_id = ? ORDER BY id DESC LIMIT 1", (account_id,)
    ).fetchone()["id"]

    logger.info("=== OUTREACH ===")
    for channel in ("email", "linkedin"):
        try:
            draft = outreach.draft_outreach(conn, dossier_id, channel=channel, provider=provider)
        except Exception as exc:
            logger.error("outreach drafting failed for %s: %s", channel, exc)
            continue
        if draft:
            status = "passed" if draft["checker_passed"] else "FAILED"
            preview = draft["body"][:100].replace("\n", " ")
            logger.info("  %-8s checker %s (draft #%d): %s...", channel, status, draft["draft_id"], preview)
        else:
            logger.info("  %-8s skipped — no opening angles to draft from", channel)

    conn.close()
    return out_path


def run_bulk(
    refetch: bool = False, include_unverified: bool = False, provider: str | None = None,
) -> list[dict]:
    """Runs every company in demo_companies.yaml. One failure doesn't stop the batch."""
    companies = list_all_companies()
    logger.info("=== BULK: %d target(s) ===", len(companies))

    results = []
    for name in companies:
        logger.info("----- %s -----", name)
        try:
            out_path = run(name, refetch=refetch, include_unverified=include_unverified, provider=provider)
            results.append({"company": name, "status": "ok", "path": str(out_path)})
        except Exception as exc:
            logger.error("bulk run failed for %s: %s", name, exc)
            results.append({"company": name, "status": "failed", "error": str(exc)})

    logger.info("=== BULK SUMMARY ===")
    for r in results:
        logger.info("  %-24s %s", r["company"], r["status"])
    return results
