# account-dossier-agent

Give it a company. It researches it on the web, keeps only the facts it can prove with a
quote, and writes a cited account brief plus a first email that can only say what the
brief proved.

```bash
python dossier.py "Cohere"
python dossier.py --domain klaviyo.com
```

[See a real output](examples/FILE-02-cohere.md), unedited: 11 sources, 108 claims, under
two minutes, $0.21 (measured 2027-01-01).

**The rule behind the design: the model finds, code decides.** A model chooses where to look,
reads pages and writes. Plain code decides which pages count, whether a quote is real, whether
the numbers match, whether two facts disagree, and whether an email may be seen by a rep.

## How it works

| Stage | Who does the work | What stops a mistake |
|---|---|---|
| **Research** (`research.py`) | Sonnet 5.6 with web search and fetch, capped at 5 searches and 3 fetches | It may only propose URLs. Our own client downloads each page again and facts are taken from that copy |
| **Fetch** (`fetcher.py`, `ats.py`, `filings.py`, `newsroom.py`) | Code: company site, feed, Greenhouse / Lever / Ashby boards, SEC filings | Trust tier is set from the URL. Pages that users publish on a company's platform do not count as the company. An SEC filer, or a job board we had to guess, counts only if it mentions the company's own domain |
| **Extract** (`extractor.py`) | Haiku 5.5, one call per page, in parallel | The quote must be on the page word for word, and every figure in the claim must be in the quote |
| **Verify** (`verifier.py`) | Code | One news site is flagged, two independent sites or the company or a regulator is verified, disagreeing figures are marked as a conflict |
| **Match** (`pressures.py`) | Patterns from `icp.yaml`, then Sonnet 5.6 for facts worded differently | The model can only link an existing fact to an existing signal, and its links never rank "high" |
| **Render** (`renderer.py`, `brief.py`) | Haiku 5.5 picks about 24 facts for the front page, by id | It cannot reword or add a fact. Everything else is listed under MORE FACTS |
| **Draft** (`outreach.py`) | Sonnet 5.6, verified facts only | Code checks citations, numbers and names, then a second call judges whether each sentence goes beyond its fact. Two failures and the draft is withheld |

What it will not do: send anything, log in anywhere, scrape LinkedIn, or write a dossier when it
cannot tell which company you mean.

## Setup

Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                                # then add your ANTHROPIC_API_KEY
pytest                                              # no key and no network needed
```

Then open `icp.yaml`. It says who you sell to and which public signals mean a company needs you.
It ships with a fictional accounts payable vendor. Put the signals you care about most at the top:
when two have equally good evidence, the higher one becomes the opening angle.

## Options

| Flag | Effect |
|---|---|
| `--domain acme.com` | Settles which company you mean. Best for short or common names |
| `--refetch` | Collect pages again. Otherwise stored pages are reused, and a page is re-read only if its text, the prompt or the model changed |
| `--no-research` | Skip the research agent. Uses fixed sources and the GDELT news index |
| `--budget 0.50` | Ceiling for this run in USD (default 1.50). A call that could cross it is never sent |
| `--provider ollama` | Run on a local model with no API key. No web research, and expect more rejected claims |
| `--all` | Every company in `demo_companies.yaml` |
| `--json` | Print the result as data |

From Python: `pipeline.run(company, domain)` returns the whole result, and
`pipeline.profile_company(domain)` returns only the checked firmographics.
`pipeline.draft_reply(dossier, lead)` answers an inbound message instead of writing a cold email. It may
use the dossier and what the lead wrote, and it may not promise anything about your product.

The [lead qualification agent](https://github.com/cmd-siri-bot/lead-triage-agent) uses all three: it finds the
leads worth answering, and this one researches the company and drafts the reply. Both repos carry the same
`icp.yaml`.

## Tests

`pytest` runs offline in about a second. Most tests exist because the bug happened: Klaviyo matched
to KLA Corp's SEC filings, "$210 million" counted as corroborating "$940 million", "9 Sales roles"
merged with "9 Legal roles", `erp` matching inside "enterprise", a stranger's newsletter trusted as Substack itself, raised *guidance* counted as raised
*funding*, and an email allowed to say a CFO had resigned.

## Known limits

- **A true quote can still be read wrong.** The checks prove the words and numbers are on the page,
  not that the model understood them. Skim the quote under References before you rely on a fact.
- **Pages that need JavaScript or a login are not read.** Some careers pages come back almost empty.
- **Only US-listed companies have filings here.** SEDAR+ (Canada) has no public API.
- **Conflict detection is narrow.** It catches the same sentence with a different figure or a "not" in
  it. It does not catch two differently worded sentences that disagree.
- **The local-model path is covered by mocked tests only** since the 2.0 rewrite.
- `dossier_embeddings` in `schema.sql` is reserved and unused.
