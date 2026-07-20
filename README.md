# account-dossier-agent

Multi-agent account research pipeline: fetch a company's website (and blog,
job board, SEC filings, and news coverage) → extract evidence-backed claims →
verify/corroborate them → render a markdown dossier → draft outreach
constrained to only what the dossier surfaced.

```
python dossier.py "Lightspeed Commerce"
```

runs scout → extract → verify → render → draft outreach end-to-end and writes
`out/FILE-NN-lightspeed-commerce.md`. Add `--all` to run every company in
`demo_companies.yaml` in one go.

## What it does

- **Scout** (`fetcher.py`, `net.py`): fetches the homepage plus a handful of
  discoverable Tier 1 pages (about, product, pricing, careers) via nav-link
  parsing (falls back to common path guesses), respecting `robots.txt` and
  rate-limiting to ~1 req/sec. HTML is cleaned to text and stored in `sources`
  with a `content_hash`. `newsroom.py` additionally finds the company's
  blog/press RSS or Atom feed (via `<link rel=alternate>` or common feed
  paths) and pulls its most recent entries through the same fetch pipeline,
  tagged `blog`/`press_release`, tier 1 — each entry's real publish date
  flows through to the extractor as a fallback `as_of_date`, which is what
  actually populates `02 RECENT DEVELOPMENTS` for a company with no filings.
  `ats.py` additionally checks the careers page for a Greenhouse, Lever, or
  Ashby embed/link and, if found, hits that platform's public JSON API
  directly for exact title/department/location data — bypassing the LLM
  entirely for that source, since the data's already structured. One
  "N open {department} roles" claim is synthesized per department, still
  evidence-quoted against a rendered listing stored as that source's
  `raw_text` for provenance. `filings.py` additionally looks up the
  company's SEC CIK (free ticker/title mapping, no key) and pulls its most
  recent non-ownership filings — prioritizing short, dated 8-K/6-K current
  reports over giant 10-K/40-F annuals — tagged `filing`, **tier 2**. A
  filing's `primaryDocument` is usually just a cover page, so each filing's
  own `index.json` is walked to concatenate every document in that
  accession (e.g. the actual press-release exhibit) into one source, with
  the real filing date as a fallback `as_of_date`. `news.py` additionally
  queries GDELT's free DOC 2.0 search index for the company name and fetches
  each on-topic hit through the same fetch/clean pipeline, tagged `news`,
  **tier 3** — the lowest-trust tier, so a lone GDELT article only ever
  earns a claim `single_source` status, never `verified`, unless something
  else corroborates it. GDELT's own query endpoint is noticeably flakier
  than the other three sources (429s and timeouts seen in testing on the
  exact same query a few seconds apart), so the query itself retries a
  couple of times with a short backoff — article fetches themselves aren't
  retried.
- **Extract** (`extractor.py` + `llm.py`): one LLM tool-call per source,
  asking for atomic claims (statement, category, confidence, optional
  `as_of_date`, verbatim `evidence_quote`). Any claim whose quote isn't an
  exact substring of the source text is rejected and printed to stdout — it
  is never stored. A near-duplicate statement found in a second source is
  merged into the existing claim as a second `claim_sources` row (this is
  what lets the verifier's corroboration rule ever fire) instead of creating
  a duplicate claim.
- **Verify** (`verifier.py`): recomputed every run — mutates each claim's
  `status`/`notes` per `schema.sql`'s own rules: 2+ sources or a single
  Tier 1/2 source → `verified`; a lone Tier 3 source → `single_source`;
  confidence below 0.3 → `dropped`. (Semantic `conflicted` detection —
  *different* claims disagreeing about the same fact — isn't implemented;
  that's a fuzzier problem than corroboration counting and is flagged as
  future work in the module docstring.)
- **Render** (`renderer.py`): every one of the template's six body sections
  plus References and Audit Trail is a real query now, not a placeholder:
  - `01 PROFILE` / `03 HIRING SIGNALS` — straight from verified claims.
  - `02 RECENT DEVELOPMENTS` — `news_event`/`financial`/`leadership` claims
    with `as_of_date` inside the last 90 days.
  - `04 LIKELY PRESSURES` / `06 OPENING ANGLES` — `pressures.py` matches
    verified claims against `icp.yaml`'s `pain_map` by keyword, scoped by
    each signal's `detect_in` list against the claim's source type. No LLM
    call — deterministic and cheap. Opening angles are the top 3 matched
    angles ranked by confidence, each tagged with a target persona.
  - `05 COMPETITIVE CONTEXT` — `competitive`/`tech_stack` claims.
  - `AUDIT TRAIL` — every `dropped`/`conflicted` claim with the verifier's
    reasoning.
  A thin-data company legitimately renders thin sections ("limited public
  footprint", "no claims dated within 90 days") — that's honest, not broken.
- **Outreach** (`outreach.py`): drafts one short email + one LinkedIn message
  per run, grounded in only the dossier's top Opening Angle — the schema's
  own comment on `dossier_claims` says it outright: *"These claim IDs are
  the ONLY facts the outreach node may use."* The draft LLM call must
  inline-cite every factual sentence as `[Cn]`; a fully deterministic
  checker (no second LLM call — same discipline as the evidence_quote
  substring check) then verifies every citation is actually in the allowed
  claim set, and flags any uncited sentence containing a digit, `$`, or `%`
  as a violation. Passes/fails and the full report are written to
  `outreach_drafts.checker_passed`/`checker_report` per `schema.sql`. Skips
  cleanly (no draft, no error) for a company with no Opening Angles —
  Lightspeed and StackAdapt both hit this path for real, since neither's
  real data matches `icp.yaml`'s AP-automation pain map.
- **Bulk mode**: `--all` loops the whole pipeline over every company in
  `demo_companies.yaml`; one company's failure is caught and logged, not
  fatal to the batch, and a pass/fail summary prints at the end.

### Caching

Two tiers, both load-bearing (not just an optimization):

1. **Account-level**: if an account already has `sources` rows and you don't
   pass `--refetch`, the network is skipped entirely — the pipeline reuses
   what's in `data/dossier.db`.
2. **Content-level** (only relevant with `--refetch`): if a re-fetched page's
   cleaned-text hash matches what's stored, the row is refreshed
   (`fetched_at`) but extraction is skipped for that source.

Both tiers self-heal: a source that was fetched but never got claims written
for it (an extraction that crashed, timed out, or was interrupted mid-run)
is retried on the *next* run regardless of hash — `needs_extraction` checks
`claim_sources` directly rather than trusting the hash alone. Caught a real
bug this way during development: a local-model timeout crashed extraction
after five blog sources were already stored, and without this check they'd
have been silently skipped as "unchanged" forever. The trade-off: a source
that legitimately yields zero claims looks identical to "never extracted"
and gets retried every run too — one extra LLM call per run for that source,
which given local-model nondeterminism (the same page returned 0 claims once
and 8 the next) is arguably a feature, not just a cost.

## Setup

Requires Python 3.11+.

```bash
python -m venv .venv
./.venv/Scripts/python -m pip install -e .   # or: pip install httpx beautifulsoup4 pyyaml anthropic

cp .env.example .env
# edit .env and set ANTHROPIC_API_KEY
```

### LLM provider

Default provider is Anthropic (`claude-sonnet-4-6` — override with
`ANTHROPIC_MODEL` in `.env` if your account uses a different model slug).

If you don't have an Anthropic key handy, or want to run offline, switch to a
local [Ollama](https://ollama.com) model instead — no API key needed:

```bash
ollama pull llama3.1   # any tool-calling-capable model works
# .env:
#   LLM_PROVIDER=ollama
#   OLLAMA_MODEL=llama3.1
```

or override per-run with `--provider ollama` / `--provider anthropic` without
touching `.env`.

Local models are noticeably worse at both the verbatim-quote requirement and
categorization — expect a higher reject rate, and occasional miscategorized
claims (e.g. a customer testimonial tagged `leadership`). That's a model
quality issue, not a pipeline bug — the live run below used `llama3.1` and
shows both effects.

## Running

```bash
python dossier.py "Lightspeed Commerce"
python dossier.py --all              # every company in demo_companies.yaml
```

- `--all` — run every company in `demo_companies.yaml` instead of one
  (mutually exclusive with passing a company name).
- `--refetch` — force re-fetching sources even if this account already has
  cached ones (see caching, above).
- `--include-unverified` / `--no-include-unverified` — also render claims
  with `status='unverified'` (default: **false** — the verifier runs every
  pipeline call, so `publishable_claims` is the honest default; useful for
  debugging what the extractor produced before/regardless of verification).
- `--provider {anthropic,ollama}` — override `LLM_PROVIDER` for this run.
- `-v` / `--verbose` — debug-level logging (full HTTP trace).

Only companies listed in `demo_companies.yaml` are accepted, but the pipeline
isn't hardcoded to Lightspeed — any of the nine listed targets work.

## Verified live run

Full run with `--refetch` (fresh fetch across all four discovery paths —
Tier 1 site, newsroom RSS, SEC EDGAR, GDELT news — Ollama/llama3.1):

```
=== SCOUT: Lightspeed Commerce (lightspeedhq.com) ===
fetched https://lightspeedhq.com (website, tier 1, ...) [changed]
...
found feed https://www.lightspeedhq.com/feed/ with 5 recent entries
...
found 5 recent filing(s) for 'Lightspeed Commerce' (CIK 0001823306)
fetched .../000182330626000032/july920266-k.htm (filing, tier 2, 4030 chars) [new]
...
GDELT query failed (attempt 1/3) — retrying in 5s
GDELT query failed (attempt 2/3) — retrying in 5s
found 2 relevant news article(s) for 'Lightspeed Commerce' via GDELT
fetched .../analysts-set-lightspeed-commerce-inc-nyselspd-target-price-at-11-27.html (news, tier 3, 8440 chars) [new]
fetched https://gfmag.com/executive-interviews/cfo-corner-asha-bakshani-lightspeed-commerce/ (news, tier 3, 8137 chars) [new]
=== EXTRACT: 2 of 17 source(s) need extraction (provider=ollama) ===
...
=== STORE: claims by category ===
  product        31
  profile        23
  leadership     12
  financial      8
  hiring         7
  other          3
  news_event     2
  risk_factor    1
  tech_stack     1
=== VERIFY ===
  single_source  12
  verified       76
=== RENDER ===
wrote dossier to out/FILE-14-lightspeed-commerce.md
```

Confirmed stable afterward (no `--refetch`) — zero network calls, zero LLM
calls, same 88 claims (76 `verified` + 12 `single_source`).

**Section 02 RECENT DEVELOPMENTS is genuinely rich now**, mixing tier 2 and
tier 3 sources, all with real filed/published dates inside the 90-day
window:

- Q1 FY2027 earnings call scheduled for July 30, 2026 (SEC filing, 2026-07-09)
- Bhawna Singh appointed Chief Technology Officer (SEC filing, 2026-05-07)
- Analyst coverage: 2 sell / 9 hold / 4 buy ratings, $11.27 average price
  target (news, 2026-07-10)
- A CFO-interview profile of Asha Bakshani — since April 2022, guided the
  2019 IPO, talks about using AI to reduce manual finance work (news,
  2026-05-31) — correctly landed as `single_source`, not `verified`, since
  it's a lone Tier 3 source

That CFO interview is worth calling out: it's real evidence of exactly the
persona `icp.yaml` targets talking about finance-ops pain in her own words
("operational efficiency through systems and automation, reducing manual
work") — but the deterministic keyword matcher in `pressures.py` doesn't
catch it, because none of its hardcoded phrases ("AP clerk," "controller,"
etc.) appear verbatim. A semantic matcher would catch this; the keyword
one, by design, won't. Documented below as a real limitation, not a bug.

(A GDELT query for just `lightspeed` during isolated testing, before this
was wired into the pipeline, separately turned up a Winnipeg Free Press
story confirming the same Upserve/Skyview Equity divestiture the EDGAR
filing mentioned — real evidence GDELT can cross-corroborate an EDGAR fact
independently. The pipeline's actual query is the exact phrase `"Lightspeed
Commerce"`, and by the time this run executed, GDELT's date-sorted top
results had moved on to the analyst report and CFO interview above instead
— worth knowing that GDELT's top hits shift run to run, not a bug.)

Two of the five filings (the proxy circular and annual MD&A) are huge once
every exhibit in the accession is concatenated (~400K chars each) —
`MAX_SOURCE_CHARS` still caps what reaches the LLM at 15K chars, so only the
first chunk of those two gets analyzed. Known, documented trade-off, not a
bug — the short, current-report-style filings (8-K/6-K) that make up most
of the budget don't hit this at all.

The generated dossier is at [out/FILE-15-lightspeed-commerce.md](out/FILE-15-lightspeed-commerce.md).

### ATS validation run (StackAdapt)

Lightspeed's own careers page is custom-built, not Greenhouse/Lever/Ashby, so
the ATS path was validated against `StackAdapt` instead (also in
`demo_companies.yaml`), which really does run its board on Greenhouse:

```
detected greenhouse job board (stackadapt): 90 open role(s)
fetched https://boards.greenhouse.io/stackadapt (careers, tier 1, 5949 chars) [new]
...
synthesized 1 department-level hiring claim(s) from greenhouse job board
```

→ `[C78] The company has 90 open General roles.` cited against a real quote
from the fetched job listing, tier 1, zero LLM calls for that claim. (Only
one department bucket here, not several, because this particular Greenhouse
board doesn't have its `departments` taxonomy configured — the API genuinely
returns nothing more granular than that for these 90 postings. Not a bug on
our end; StackAdapt/Klaviyo/Braze/Duolingo/Docebo/Faire don't run on any of
the three platforms at all, Wealthsimple and Cohere run on Ashby.) The fetch
itself took 0.78s once the request stopped asking Greenhouse for full HTML
job descriptions it never needed (`content=true` — dropping it fixed a real
15s-timeout flake found during testing). Full dossier at
[out/FILE-10-stackadapt.md](out/FILE-10-stackadapt.md).

### Outreach validation run

Neither Lightspeed nor StackAdapt's real data matches `icp.yaml`'s
AP-automation pain map — both correctly skip outreach drafting in the real
pipeline (`no opening angles for account 1 — nothing to draft outreach from`).
To validate the drafting + checker path itself with a real LLM call (not a
mock), a seeded scenario with a genuine "hiring 2 AP clerks" claim was run
through `outreach.draft_outreach()` directly:

```
angles: [{'angle': 'Headcount avoidance: absorb volume growth without adding
clerks', 'persona': 'AP Manager', 'pressure': 'Invoice volume is outgrowing
manual processing', 'claim_ids': [93]}]

DRAFT (email): "Hi AP Manager, I came across that Acme Retail is hiring 2 AP
clerks to join its finance team [C93]. We help finance teams scale without
scaling headcount by automating the full accounts-payable cycle. Would you
like to learn more about how our platform can support your team?"
checker_passed: true — cited_claim_ids: [93], invalid_citations: [],
uncited_fact_shaped_sentences: []
```

The LinkedIn variant against the same scenario also passed. The checker
logic itself (citation-validity check, uncited-fact-shaped-sentence check)
was additionally unit-tested against three hand-built cases — a clean draft,
one citing a claim ID outside the allowed set, and one with an uncited
dollar figure — all three came back with the expected pass/fail verdict.

### Bulk mode validation

`list_all_companies()` correctly reads all nine `demo_companies.yaml`
entries. `run_bulk()`'s failure-isolation and summary logic was verified by
substituting a stub for `pipeline.run` that raises for one company (`Braze`)
and succeeds for the rest — the batch completed all nine, reported 8 ok / 1
failed, and the summary listed each by name. A full real `--all` run across
all nine companies was not executed end-to-end (each company takes several
minutes with local Ollama across four source types; nine of them is a
multi-hour commitment) — the orchestration is proven, and any single company
within it already has thorough real-data validation above.

## Project layout

```
dossier.py                  # entry point: python dossier.py "Company Name"
schema.sql                  # data model (unmodified)
icp.yaml                    # pain map, consumed by pressures.py
dossier_template.md         # target output format
demo_companies.yaml         # target list
src/dossier_agent/
  config.py       # env loading, constants
  db.py           # schema bootstrap + connection helper
  net.py          # shared fetch/robots.txt/rate-limit/html-to-text
  fetcher.py      # scout: Tier 1 discovery, store_page/store_text cache primitives
  newsroom.py     # RSS/Atom feed discovery for blog/press sources
  ats.py          # Greenhouse/Lever/Ashby job-board detection + claim synthesis
  filings.py      # SEC EDGAR filing discovery (Tier 2)
  news.py         # GDELT news search discovery (Tier 3)
  llm.py          # shared prompt/tool schema, Anthropic + Ollama backends
  extractor.py    # claim validation, storage, corroboration merge
  verifier.py     # status/notes mutation per schema.sql rules
  pressures.py    # icp.yaml pain_map matching for sections 04/06
  renderer.py     # dossier_template.md filling, all sections
  outreach.py     # drafts + deterministic citation checker
  pipeline.py     # fixed orchestrator (scout->extract->verify->render->outreach) + bulk mode
  cli.py          # argparse CLI (single company or --all)
data/dossier.db   # SQLite (created on first run)
out/              # rendered dossiers
```

## What's still not built

Done: the full data-source expansion — RSS/newsroom (`newsroom.py`), ATS job
boards (`ats.py`), SEC EDGAR filings (`filings.py`), GDELT news (`news.py`)
— plus the outreach node (`outreach.py`) and bulk mode, each validated
against real live data (Lightspeed and, for ATS, StackAdapt) or a real LLM
call against a seeded scenario where real data didn't exercise the path.
`schema.sql` needed zero changes throughout — every category, source_type,
tier, and table this required (including `outreach_drafts`) was already
anticipated in the original data model.

Known, deliberately out-of-scope gaps:

- **SEDAR/SEDAR+** — no public API exists yet (the CSA calls one a
  "longer-term objective"); a Canadian-only filer with no EDGAR match just
  gets no Tier 2 sources. Documented, not silently papered over.
- **Semantic conflict detection** — `conflicted` status exists in the schema
  but nothing assigns it yet; would need comparing different claims about
  the same fact for disagreement, not just counting corroborating sources.
- **Quote-relevance / semantic-signal checking** — the substring check
  catches fabricated quotes but not a *real* quote misapplied to an
  unrelated claim, and the pain-map matcher is keyword-only so it misses a
  real CFO explicitly describing finance-automation pain in her own words
  because none of the hardcoded phrases appear verbatim (both seen during
  testing — see the live-run notes above). Either would need a semantic
  (LLM-based) pass rather than string matching — not attempted yet.
- **RAG / semantic dossier search** — `dossier_embeddings` exists in the
  schema for "researched anyone like this?" but nothing populates or queries
  it yet; makes more sense once `--all` has actually been run for real and
  there's more than one or two dossiers to search across.
- Parallelism, retries beyond the basics already in place, LinkedIn
  scraping — untouched, same as before.
