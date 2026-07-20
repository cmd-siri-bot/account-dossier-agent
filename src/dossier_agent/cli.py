from __future__ import annotations

import argparse
import logging

from . import pipeline


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="dossier",
        description="Fetch -> extract -> verify -> render -> draft outreach for an account dossier.",
    )
    parser.add_argument(
        "company", nargs="?",
        help='Company name as listed in demo_companies.yaml, e.g. "Lightspeed Commerce". '
             "Omit when using --all.",
    )
    parser.add_argument(
        "--all", action="store_true",
        help="Run every company listed in demo_companies.yaml instead of one. "
             "One failure doesn't stop the batch; a summary prints at the end.",
    )
    parser.add_argument(
        "--refetch", action="store_true",
        help="Force re-fetching sources even if this account already has cached ones.",
    )
    parser.add_argument(
        "--include-unverified", action=argparse.BooleanOptionalAction, default=False,
        help="Also render claims with status='unverified' (default: false — the verifier "
             "runs every pipeline call, so publishable_claims is the honest default now).",
    )
    parser.add_argument(
        "--provider", choices=["anthropic", "ollama"], default=None,
        help="Override LLM_PROVIDER from .env for this run (anthropic or ollama).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug-level logging.")
    args = parser.parse_args()

    if not args.all and not args.company:
        parser.error("company is required unless --all is given")
    if args.all and args.company:
        parser.error("pass either a company name or --all, not both")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.all:
        results = pipeline.run_bulk(
            refetch=args.refetch, include_unverified=args.include_unverified, provider=args.provider
        )
        failed = [r for r in results if r["status"] != "ok"]
        print(f"\nBulk run complete: {len(results) - len(failed)}/{len(results)} succeeded.")
        if failed:
            print("Failed:", ", ".join(r["company"] for r in failed))
    else:
        out_path = pipeline.run(
            args.company,
            refetch=args.refetch,
            include_unverified=args.include_unverified,
            provider=args.provider,
        )
        print(f"\nDossier written to: {out_path}")


if __name__ == "__main__":
    main()
