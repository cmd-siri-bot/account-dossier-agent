-- account-dossier-agent · schema.sql
-- Dialect: SQLite. Databases created by v0.1 are upgraded in place by db.py.
-- Core idea: every fact in a dossier is a CLAIM with provenance.
-- Extractors write claims → verifier mutates status/confidence →
-- dossier renders from surviving claims → outreach checker validates against them.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------
-- Accounts: one row per target company
-- ---------------------------------------------------------------
CREATE TABLE accounts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT NOT NULL,
    domain               TEXT,                          -- canonical website, e.g. lightspeedhq.com
    ticker               TEXT,                          -- NULL for private companies
    filings_jurisdiction TEXT CHECK (filings_jurisdiction IN ('EDGAR','SEDAR','NONE')) DEFAULT 'NONE',
    icp_version          TEXT,                          -- which icp.yaml version this run used
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------
-- Sources: every fetched document, cached for cheap re-runs
-- ---------------------------------------------------------------
CREATE TABLE sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id   INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    url          TEXT NOT NULL,
    source_type  TEXT NOT NULL CHECK (source_type IN
                   ('website','product_page','pricing','careers','blog',
                    'press_release','filing','news','other')),
    tier         INTEGER NOT NULL CHECK (tier IN (1,2,3)),  -- 1 self-published, 2 regulatory, 3 news/web
    fetched_at   TEXT NOT NULL DEFAULT (datetime('now')),
    http_status  INTEGER,
    content_hash TEXT,                                  -- sha256 of raw_text → skip re-extraction if unchanged
    raw_text     TEXT,                                  -- cleaned text, not HTML
    published_date  TEXT,                               -- feed, filing or article date
    extraction_key  TEXT,                               -- hash of text + prompt + model that produced the claims
    rejected_reason TEXT,                               -- set when the page turned out not to be about this company
    UNIQUE (account_id, url)
);

-- ---------------------------------------------------------------
-- Claims: the atomic unit of the whole system
-- ---------------------------------------------------------------
CREATE TABLE claims (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    statement     TEXT NOT NULL,                        -- normalized fact, one sentence, third person
    category      TEXT NOT NULL CHECK (category IN
                    ('profile','product','financial','hiring','leadership',
                     'news_event','risk_factor','tech_stack','competitive','other')),
    confidence    REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    status        TEXT NOT NULL DEFAULT 'unverified' CHECK (status IN
                    ('unverified',       -- fresh from an extractor
                     'verified',         -- stated by 2+ independent sites OR one Tier 1/2 source
                     'single_source',    -- kept but flagged: one Tier 3 source, or an inference
                     'conflicted',       -- sources disagree; excluded from dossier body
                     'dropped')),        -- verifier rejected it
    as_of_date    TEXT,                                 -- when the fact was true (news date, filing period)
    extracted_at  TEXT NOT NULL DEFAULT (datetime('now')),
    notes         TEXT                                  -- verifier's reasoning, e.g. why downgraded
);

-- A claim can be supported by multiple sources; corroboration lives here.
-- evidence_quote is the verbatim span from THAT source backing the claim.
CREATE TABLE claim_sources (
    claim_id       INTEGER NOT NULL REFERENCES claims(id)  ON DELETE CASCADE,
    source_id      INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    evidence_quote TEXT NOT NULL,
    PRIMARY KEY (claim_id, source_id)
);

-- ---------------------------------------------------------------
-- Profile: one checked value per field, for anything that scores on it
-- ---------------------------------------------------------------
CREATE TABLE profile_facts (
    account_id     INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    field          TEXT NOT NULL,                       -- employees, hq_country, funding_stage, industry, ...
    value          TEXT NOT NULL,
    source_url     TEXT NOT NULL,
    evidence_quote TEXT NOT NULL,
    checked_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (account_id, field)
);

-- ---------------------------------------------------------------
-- Dossiers: rendered snapshots (FILE-XX), immutable once generated
-- ---------------------------------------------------------------
CREATE TABLE dossiers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id       INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    file_number      TEXT NOT NULL,                     -- e.g. 'FILE-07'
    template_version TEXT NOT NULL,
    generated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    markdown         TEXT NOT NULL,
    html_path        TEXT                               -- styled version for sirirama.info
);

-- Which claims fed which section → makes the citation trail queryable
CREATE TABLE dossier_claims (
    dossier_id INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
    claim_id   INTEGER NOT NULL REFERENCES claims(id)   ON DELETE CASCADE,
    section    TEXT NOT NULL CHECK (section IN
                 ('profile','recent_developments','hiring_signals',
                  'likely_pressures','competitive_context','opening_angles')),
    PRIMARY KEY (dossier_id, claim_id, section)
);

-- ---------------------------------------------------------------
-- Outreach: final node, constrained to dossier claims
-- ---------------------------------------------------------------
CREATE TABLE outreach_drafts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    dossier_id     INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
    channel        TEXT NOT NULL CHECK (channel IN ('email','linkedin','reply')),
    variant        INTEGER NOT NULL DEFAULT 1,
    body           TEXT NOT NULL,
    checker_passed INTEGER NOT NULL DEFAULT 0,          -- 0/1: did every sentence trace to a claim?
    checker_report TEXT,                                -- JSON: per-sentence trace or violation
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------
-- RAG layer: one embedding per dossier for "researched anyone like this?"
-- ---------------------------------------------------------------
CREATE TABLE dossier_embeddings (
    dossier_id INTEGER PRIMARY KEY REFERENCES dossiers(id) ON DELETE CASCADE,
    model      TEXT NOT NULL,
    vector     BLOB NOT NULL                            -- packed float32 array
);

-- ---------------------------------------------------------------
-- Indexes & convenience views
-- ---------------------------------------------------------------
CREATE INDEX idx_sources_account  ON sources(account_id);
CREATE INDEX idx_claims_account   ON claims(account_id, status);
CREATE INDEX idx_claims_category  ON claims(account_id, category);

-- Claims eligible to appear in a dossier body
CREATE VIEW publishable_claims AS
SELECT c.*,
       COUNT(cs.source_id)  AS source_count,
       MIN(s.tier)          AS best_tier
FROM claims c
JOIN claim_sources cs ON cs.claim_id = c.id
JOIN sources s        ON s.id = cs.source_id
WHERE c.status IN ('verified','single_source')
GROUP BY c.id;
