import pytest

from dossier_agent import config, db, extractor, fetcher, llm, verifier

COMPANY = {"name": "Acme", "domain": "acme.com", "description": None}


def add(conn, account, url, text, tier=1, kind="website", published=None):
    sid = fetcher.store_text(conn, account, url, kind, tier, text, published)
    return next(s for s in fetcher.stored_sources(conn, account) if s["id"] == sid)


def claim(statement, quote=None, category="profile", support="stated", as_of=None):
    return {"statement": statement, "evidence_quote": quote or statement, "category": category,
            "support": support, "as_of_date": as_of}


def read(conn, account, source, *claims, about="yes"):
    return extractor.store_page_claims(conn, account, source, {"about_target": about, "claims": list(claims)}, COMPANY, "k")


def statuses(conn, account):
    verifier.verify_account(conn, account)
    return {r["statement"]: (r["status"], r["notes"]) for r in conn.execute("SELECT * FROM claims")}


def test_different_revenue_figures_are_a_conflict_not_corroboration(conn, account):
    a, b = "Acme revenue was $210 million in fiscal 2025.", "Acme revenue was $940 million in fiscal 2025."
    read(conn, account, add(conn, account, "https://acme.com", a), claim(a, category="financial"))
    read(conn, account, add(conn, account, "https://acme.com/news", b), claim(b, category="financial"))
    got = statuses(conn, account)
    assert got[a][0] == got[b][0] == "conflicted"
    assert "940" in got[a][1]


def test_company_or_regulator_beats_news(conn, account):
    a, b = "Acme has 900 employees.", "Acme has 400 employees."
    read(conn, account, add(conn, account, "https://acme.com", a), claim(a))
    read(conn, account, add(conn, account, "https://news.com/x", b, 3, "news"), claim(b))
    got = statuses(conn, account)
    assert got[a][0] == "verified" and got[b][0] == "conflicted"


def test_corroboration_needs_two_sites_not_two_pages(conn, account):
    s = "Acme opened an office in Berlin."
    read(conn, account, add(conn, account, "https://news.com/1", s, 3, "news"), claim(s))
    read(conn, account, add(conn, account, "https://news.com/2", s + " ", 3, "news"), claim(s))
    assert statuses(conn, account)[s][0] == "single_source"
    read(conn, account, add(conn, account, "https://other.com/1", s, 3, "news"), claim(s))
    assert statuses(conn, account)[s][0] == "verified"


def test_inference_is_never_verified(conn, account):
    s = "Acme is growing quickly."
    read(conn, account, add(conn, account, "https://acme.com", s), claim(s, support="inferred"))
    assert statuses(conn, account)[s][0] == "single_source"


def test_edited_page_retires_its_old_claims(conn, account):
    old, new = "Acme has 3 open Finance roles.", "Acme has 1 open Finance role."
    read(conn, account, add(conn, account, "https://acme.com/careers", old, kind="careers"), claim(old, category="hiring"))
    read(conn, account, add(conn, account, "https://acme.com/careers", new, kind="careers"), claim(new, category="hiring"))
    got = statuses(conn, account)
    assert got[old][0] == "dropped" and got[new][0] == "verified"


def test_restated_claim_keeps_its_id(conn, account):
    s = "Acme sells invoicing software."
    read(conn, account, add(conn, account, "https://acme.com", s), claim(s))
    before = conn.execute("SELECT id FROM claims").fetchall()
    read(conn, account, add(conn, account, "https://acme.com", s + " More."), claim(s))
    assert conn.execute("SELECT id FROM claims").fetchall() == before


@pytest.mark.parametrize("bad,why", [
    (claim("Acme has 500 employees.", "We have a growing team"), "number"),
    (claim("Acme is large.", "Acme is a very large company"), "verbatim"),
    (claim("Acme is large.", "We have a growing team", category="gossip"), "malformed"),
])
def test_gate_rejects(bad, why):
    source = {"raw_text": "We have a growing team in Ohio.", "source_type": "website", "published_date": None}
    assert why in extractor.check_claim(bad, source)


def test_page_about_a_namesake_is_not_used(conn, account):
    text = "Acme Anvils makes anvils in Ohio."
    source = add(conn, account, "https://news.com/anvils", text, 3, "news")
    assert read(conn, account, source, claim(text), about="no")["stored"] == 0
    assert "not clearly about Acme" in fetcher.stored_sources(conn, account)[0]["rejected_reason"]


def test_published_date_survives_a_cached_rerun(conn, account):
    add(conn, account, "https://news.com/1", "text", 3, "news", "2026-12-01")
    add(conn, account, "https://news.com/1", "text", 3, "news")
    assert fetcher.stored_sources(conn, account)[0]["published_date"] == "2026-12-01"


def test_pages_are_read_once_unless_something_changed(conn, account, monkeypatch):
    calls = []
    monkeypatch.setattr(llm, "structured", lambda *a, **k: calls.append(1) or {"about_target": "yes", "claims": []})
    add(conn, account, "https://acme.com", "Nothing to say here.")
    go = lambda: extractor.extract_all(conn, account, fetcher.stored_sources(conn, account), COMPANY, "anthropic")
    go(), go()
    assert len(calls) == 1, "a page that yields nothing must not be re-read on every run"
    monkeypatch.setattr(config, "EXTRACT_MODEL", "another-model")
    go()
    assert len(calls) == 2


def test_one_failing_page_does_not_lose_the_others(conn, account, monkeypatch):
    def model(system, user, schema, **k):
        if "BROKEN" in user:
            raise llm.LLMError("refused")
        return {"about_target": "yes", "claims": [claim("Acme sells invoicing software.")]}
    monkeypatch.setattr(llm, "structured", model)
    add(conn, account, "https://acme.com/a", "BROKEN")
    add(conn, account, "https://acme.com/b", "Acme sells invoicing software.")
    totals = extractor.extract_all(conn, account, fetcher.stored_sources(conn, account), COMPANY, "anthropic")
    assert (totals["failed"], totals["stored"]) == (1, 1)
    assert fetcher.stored_sources(conn, account)[0]["extraction_key"] is None, "failed page is retried next time"


def test_v01_database_is_upgraded_in_place(tmp_path):
    path = tmp_path / "old.db"
    old = db.get_connection(path)
    old.executescript("""
        CREATE TABLE accounts (id INTEGER PRIMARY KEY, name TEXT, domain TEXT, icp_version TEXT);
        CREATE TABLE sources (id INTEGER PRIMARY KEY, account_id INTEGER, url TEXT);
        INSERT INTO accounts VALUES (1, 'Acme', 'acme.com', '0.1');""")
    old.close()
    conn = db.bootstrap(path)
    assert {"published_date", "extraction_key"} <= {r["name"] for r in conn.execute("PRAGMA table_info(sources)")}
    assert conn.execute("SELECT COUNT(*) FROM profile_facts").fetchone()[0] == 0
    assert db.get_or_create_account(conn, "ACME Inc", "ACME.com") == 1


def test_a_date_taken_from_the_page_is_flagged_not_verified(conn, account):
    source = add(conn, account, "https://acme.com/news", "Third quarter 2026 results\nAcme had 200 customers.")
    s = "Acme had 200 customers in 2026."
    assert read(conn, account, source, claim(s, "Acme had 200 customers."))["stored"] == 1
    status, note = statuses(conn, account)[s]
    assert status == "single_source" and "date comes from elsewhere" in note
