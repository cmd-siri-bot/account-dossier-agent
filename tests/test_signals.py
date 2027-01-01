from datetime import date, timedelta

import pytest

from dossier_agent import brief, icp, llm, pressures, profile

ICP = icp.load()
NOW, OLD = date.today().isoformat(), (date.today() - timedelta(days=900)).isoformat()


def c(i, statement, types=("news",), status="verified", as_of=NOW):
    return {"id": i, "statement": statement, "types": set(types), "status": status, "category": "other", "as_of_date": as_of}


def signals(*claims):
    return {m["signal_id"]: m["confidence_level"] for m in pressures.match_patterns(list(claims), ICP)}


@pytest.mark.parametrize("claim,expected", [
    (c(1, 'The company has 3 open "AP Specialist" roles.', ["careers"]), "hiring_ap_clerks"),
    (c(1, 'The company has 1 open "AP Specialist" role.', ["careers"]), None),
    (c(1, "Acme serves enterprise customers.", ["blog"]), None),          # "erp" inside "enterprise"
    (c(1, "Acme is implementing a new ERP.", ["careers"]), "erp_change"),
    (c(1, "Acme expanded into Germany."), "international_expansion"),
    (c(1, "Acme expanded its range into March."), None),
    (c(1, "Acme launched a feature in March 2026."), None),
    (c(1, "Acme expanded into Germany.", as_of=OLD), None),
    (c(1, "Acme raised $80 million in a Series C round."), "hypergrowth"),
    (c(1, "Acme raised $80 million in a Series C round.", as_of=OLD), None),
    (c(1, "Acme raised its FY26 revenue guidance to $1.5 billion."), None),
    (c(1, "Dana Lee will succeed Sam Roe as Acme's Chief Financial Officer."), "new_finance_leader"),
    (c(1, "Acme appointed Dana Lee as Chief Financial Officer."), "new_finance_leader"),
    (c(1, "Acme sells game controllers.", ["website"]), None),
    (c(1, "Acme reported a material weakness in its controls.", ["filing"]), "controls_risk"),
    (c(1, "Acme pays its creators every month.", ["website"]), "payout_model"),
])
def test_patterns(claim, expected):
    assert set(signals(claim)) == ({expected} if expected else set())


def test_count_rule_adds_up_titles_without_double_counting_the_summary():
    summary = c(1, "The company has 1 open Finance role: AP Specialist (1).", ["careers"])
    one, two = (c(i, f'The company has 1 open "AP {t}" role.', ["careers"]) for i, t in ((2, "Specialist"), (3, "Clerk")))
    assert "hiring_ap_clerks" not in signals(summary, one)
    assert "hiring_ap_clerks" in signals(summary, one, two)


def test_undated_news_ranks_low():
    assert signals(c(1, "Acme expanded into Germany.", as_of=None)) == {"international_expansion": "low"}


def test_meaning_pass_links_only_real_claims_to_real_signals(monkeypatch):
    claims = [c(1, "Acme's CFO said her team still keys invoices by hand.", status="single_source"),
              c(2, 'The company has 1 open "AP Clerk" role.', ["careers"])]
    monkeypatch.setattr(llm, "structured", lambda *a, **k: {"links": [
        {"claim_id": 1, "signal_id": "controls_risk", "reason": ""}, {"claim_id": 9, "signal_id": "controls_risk", "reason": ""},
        {"claim_id": 1, "signal_id": "made_up", "reason": ""}, {"claim_id": 2, "signal_id": "hiring_ap_clerks", "reason": ""}]})
    found = pressures.match_meaning(claims, ICP, set())
    assert [(m["claim_id"], m["signal_id"], m["confidence_level"]) for m in found] == [(1, "controls_risk", "low")]


@pytest.mark.parametrize("item,statement,ok", [
    ({"field": "employees", "value": "1,100"}, "Acme employs about 1,100 people.", True),
    ({"field": "employees", "value": "1,100"}, "Acme serves 1,100 customers.", False),
    ({"field": "employees", "value": "1,500"}, "Acme employs about 1,100 people.", False),
    ({"field": "hq_country", "value": "US"}, "Acme is based in Ohio.", True),
    ({"field": "hq_country", "value": "United States"}, "Acme is based in Ohio.", False),
    ({"field": "funding_stage", "value": "series_z"}, "Acme raised a Series Z.", False),
])
def test_profile_values_are_checked(item, statement, ok):
    assert (profile.check(item, {"statement": statement}, ICP) is None) is ok


@pytest.mark.parametrize("text,n", [("201-500", 350), ("1,200+", 1200), ("about 90", 90), ("unknown", None), (None, None)])
def test_employee_estimate(text, n):
    assert profile.employee_estimate(text) == n


def test_icp_is_validated(tmp_path):
    bad = tmp_path / "icp.yaml"
    bad.write_text("schema_version: '0.1'")
    with pytest.raises(ValueError, match="schema_version"):
        icp.load(bad)


def test_one_ap_manager_opening_is_a_signal_of_its_own():
    assert signals(c(1, 'The company has 1 open "Accounts Payable Manager" role.', ["careers"])) == {"hiring_ap_leader": "high"}


def test_front_page_picks_cannot_invent_claims(monkeypatch):
    claims = [c(i, f"Fact {i}.") for i in range(1, 60)]
    monkeypatch.setattr(llm, "structured", lambda *a, **k: {"claim_ids": [5, 999, 5, 3]})
    assert brief.pick_key_claims(claims, ICP) == {3, 5}
    assert brief.pick_key_claims(claims[:10], ICP) == set(range(1, 11))  # short list: no call, nothing left out


def test_equal_evidence_goes_to_the_higher_entry_in_the_pain_map():
    claims = [c(1, 'The company has 1 open "AP Manager" role.', ["careers"]),
              *(c(i, f"Acme raised ${i} million from investors.") for i in range(2, 6))]
    angles = pressures.top_angles(pressures.match_patterns(claims, ICP))
    assert [a["signal_id"] for a in angles] == ["hiring_ap_leader", "hypergrowth"]
