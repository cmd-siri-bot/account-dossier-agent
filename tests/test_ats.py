import json

import pytest

from dossier_agent import ats, extractor, facts, fetcher

JOBS = (
    [{"title": "AP Specialist", "department": "Finance", "location": "Toronto"}] * 3
    + [{"title": "Controller", "department": "Finance", "location": "Remote (US)"}]
    + [{"title": f"Account Executive {i}", "department": "Sales", "location": "NYC"} for i in range(9)]
    + [{"title": f"Counsel {i}", "department": "Legal", "location": "NYC"} for i in range(9)]
    + [{"title": "Engineer (Backend)", "department": "", "location": ""}]
)


@pytest.mark.parametrize("text,expected", [
    ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>', ("greenhouse", "acme")),
    ('<iframe src="https://job-boards.greenhouse.io/embed/job_board?b=1&amp;for=acme-inc">', ("greenhouse", "acme-inc")),
    ("https://boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
    ("https://jobs.lever.co/acme", ("lever", "acme")),
    ("https://jobs.ashbyhq.com/acme", ("ashby", "acme")),
    ("https://acme.com/careers", None),
])
def test_board_detection(text, expected):
    assert ats.detect(text) == expected


def test_board_claims_keep_titles_and_every_department():
    statements = [c["statement"] for c in ats.claims_from_board(ats.render_board(JOBS))]
    assert "The company has 4 open Finance roles: AP Specialist (3), Controller (1)." in statements
    assert 'The company has 3 open "AP Specialist" roles.' in statements
    assert any(s.startswith("The company has 9 open Sales roles") for s in statements)
    assert any(s.startswith("The company has 9 open Legal roles") for s in statements)
    assert "The company has 1 open role: Engineer (Backend) (1)." in statements


def test_every_board_claim_is_stored_with_its_rows_as_evidence(conn, account):
    """Counts are made by code, so "AP Specialist (3)" must not fail the number-in-quote check."""
    text = ats.render_board(JOBS)
    fetcher.store_text(conn, account, "https://jobs.lever.co/acme", "careers", 1, text)
    totals = extractor.extract_all(conn, account, fetcher.stored_sources(conn, account),
                                   {"name": "Acme", "domain": "acme.com"}, "anthropic")
    assert totals["rejected"] == 0 and totals["stored"] == len(ats.claims_from_board(text))
    for row in conn.execute("SELECT evidence_quote FROM claim_sources"):
        assert facts.find_quote(row["evidence_quote"], text)


def test_greenhouse_departments_come_from_the_department_tree(web):
    web["https://boards-api.greenhouse.io/v1/boards/acme/departments"] = json.dumps({"departments": [
        {"name": "Finance", "jobs": [{"id": 1, "title": "Controller", "location": {"name": "NYC"}}]},
        {"name": "No Department", "jobs": [{"id": 2, "title": "Chef", "location": None}]}]})
    assert ats.fetch_jobs("greenhouse", "acme") == [
        {"title": "Controller", "department": "Finance", "location": "NYC"},
        {"title": "Chef", "department": "", "location": ""}]


def test_a_guessed_board_must_mention_the_companys_domain(web):
    url = "https://boards-api.greenhouse.io/v1/boards/bolt/"
    web[url + "jobs?content=true"] = '{"jobs": [{"content": "Bolt (bolt.eu) is a ride app"}]}'
    web[url + "departments"] = '{"departments": [{"name": "Ops", "jobs": [{"id": 1, "title": "Driver"}]}]}'
    assert ats.find_board("bolt.com") is None
    assert ats.find_board("bolt.eu")["jobs"][0]["title"] == "Driver"
