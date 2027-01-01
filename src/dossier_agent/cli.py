from __future__ import annotations

import argparse
import json
import logging
import sys

from . import config, pipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dossier", description="Research a company, prove every claim, and draft a first message from the proof.")
    parser.add_argument("company", nargs="?", help='company name, e.g. "Faire"')
    parser.add_argument("--domain", help="company website. Settles which company you mean when names are shared")
    parser.add_argument("--all", action="store_true", help="run every company in demo_companies.yaml")
    parser.add_argument("--refetch", action="store_true", help="collect sources again instead of using stored ones")
    parser.add_argument("--no-research", action="store_true",
                        help="skip the web research agent and use only the fixed sources")
    parser.add_argument("--include-unverified", action="store_true", help="also render claims not yet verified")
    parser.add_argument("--provider", choices=["anthropic", "ollama"], help="override LLM_PROVIDER")
    parser.add_argument("--budget", type=float, metavar="USD",
                        help=f"refuse model calls past this much per run (default {config.BUDGET_USD:.2f})")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)
    if args.all == bool(args.company or args.domain):
        parser.error("give a company name or --domain, or use --all on its own")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "anthropic", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    options = dict(refetch=args.refetch, include_unverified=args.include_unverified, provider=args.provider,
                   use_research=not args.no_research, budget_usd=args.budget)

    if args.all:
        results = pipeline.run_bulk(**options)
        for r in results:
            print(f"{r['company']:<24} {r['status']:<7} {r.get('path') or r.get('error')}")
        return int(any(r["status"] != "ok" for r in results))

    try:
        result = pipeline.run(args.company, args.domain, **options)
    except pipeline.CompanyNotIdentified as exc:
        print(f"Not identified: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result.as_dict(), indent=2))
        return 0
    print(f"\nDossier: {result.path}")
    print(f"{result.sources} sources, {result.claims.get('verified', 0)} verified claims, ${result.cost_usd:.2f} in model calls")
    for w in result.warnings:
        print(f"Warning: {w}")
    for d in result.drafts:
        print(f"\n--- {d['channel']} to the {d['persona']} ---")
        print(d["text"] if d["passed"] else "Withheld: " + "; ".join(d["report"][-1]["problems"]))
    if not result.drafts:
        print("No message drafted: no verified claim supports an opening angle.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
