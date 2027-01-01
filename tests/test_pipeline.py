import pytest

from dossier_agent import fetcher, llm, pipeline, research


def model(system, user, schema, *, purpose, **k):
    if purpose == "extract":
        text = user.split("<page>\n")[1].split("\n</page>")[0]
        return {"about_target": "yes", "claims": [{
            "statement": line, "evidence_quote": line, "as_of_date": None, "category": "profile", "support": "stated"}
            for line in text.split("\n") if line.endswith(".")]}
    return {"profile": {"profile": []}, "signals": {"links": []}, "brief": {"claim_ids": []}, "judge": {"problems": []},
            "draft": {"body": "Zenith pays its creators every month [C1]. Worth a chat?"}}[purpose]


@pytest.fixture
def any_company(web, monkeypatch):
    web["https://zenith.io"] = "<p>Zenith pays its creators every month.</p><p>Zenith is based in Ohio.</p>"
    monkeypatch.setattr(llm, "structured", model)
    monkeypatch.setattr(research, "investigate", lambda *a, **k: {
        "company_name": "Zenith", "domain": "zenith.io", "description": "d", "us_ticker": None, "sources": []})


def test_any_company_end_to_end(any_company):
    r = pipeline.run("Zenith")  # not in demo_companies.yaml: used to raise ValueError
    assert r.domain == "zenith.io" and r.claims == {"verified": 2}
    assert r.angles[0]["signal_id"] == "payout_model" and r.angles[0]["evidence"][0]["url"] == "https://zenith.io"
    assert [d["passed"] for d in r.drafts] == [True, True]
    assert "Zenith pays its creators" in open(r.path).read()


def test_second_run_uses_the_cache(any_company, monkeypatch):
    pipeline.run("Zenith")
    monkeypatch.setattr(fetcher, "fetch_company", lambda *a, **k: pytest.fail("fetched again"))
    assert pipeline.run(domain="zenith.io").claims == {"verified": 2}


def test_research_failure_degrades_to_fixed_sources(any_company, monkeypatch):
    def boom(*a, **k):
        raise llm.LLMError("down")
    monkeypatch.setattr(research, "investigate", boom)
    monkeypatch.setattr(fetcher.news, "discover_news", lambda name: [])
    r = pipeline.run("Zenith", "zenith.io")
    assert r.claims["verified"] == 2 and "research agent failed" in r.warnings[0]


def test_unidentified_company_is_refused(monkeypatch):
    monkeypatch.setattr(research, "investigate", lambda *a, **k: None)
    with pytest.raises(pipeline.CompanyNotIdentified):
        pipeline.run("Something Nobody Knows")


def test_profile_company_returns_evidence(any_company):
    r = pipeline.profile_company("zenith.io")
    assert r["company"] == "Zenith" and r["profile"] == {} and r["evidence"] == []


def test_a_quick_profile_does_not_pass_for_full_research(any_company, monkeypatch):
    pipeline.profile_company("zenith.io")
    asked = []
    finding = research.investigate()
    monkeypatch.setattr(research, "investigate", lambda *a, **k: asked.append(a) or finding)
    pipeline.run("Zenith", "zenith.io")
    assert len(asked) == 1
