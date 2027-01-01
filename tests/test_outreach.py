import json

import pytest

from dossier_agent import fetcher, icp, llm, outreach, pressures, renderer

ICP = icp.load()
CLAIMS = {93: "Acme has 2 open AP Clerk roles.", 94: "Acme opened an office in Berlin in 2026."}
GOOD = ("Hi {{first_name}},\n\nI saw Acme has 2 open AP Clerk roles [C93]. Teams in that spot often find invoice volume "
        "outgrows the process.\n\nWorth a short chat?\n\n{{sender_name}}")


def problems(body, channel="email"):
    return outreach.check_draft(body, CLAIMS, "Acme", ICP, channel)


def test_good_draft_passes():
    assert problems(GOOD) == []


@pytest.mark.parametrize("body,why", [
    ("You are hiring 200 AP clerks across nine countries [C93].", "200"),
    ("You have 2 open AP Clerk roles in Tokyo [C93].", "tokyo"),
    ("You have 2 open AP Clerk roles [C12].", "C12"),
    ("Your CFO resigned after the audit. You are hiring 2 AP clerks [C93].", "without a citation"),
    ("Acme is clearly struggling. You are hiring 2 AP clerks [C93].", "without a citation"),
    ("We noticed your controller left. You are hiring 2 AP clerks [C93].", "without a citation"),
    ("Your team is drowning and would love help. You are hiring 2 AP clerks [C93].", "without a citation"),
    ("We save teams 80% of their time. You are hiring 2 AP clerks [C93].", "no citation"),
    ("Hi, want to chat about payables?", "cites nothing"),
    (GOOD + " word" * 140, "too long"),
])
def test_bad_drafts_fail(body, why):
    assert any(why in p for p in problems(body)), problems(body)


@pytest.mark.parametrize("sentence", [
    "We help finance teams pay your kind of supplier in one run.", "If that sounds familiar, happy to show you how.",
    "Would you be open to a short call?", "Finance teams in that spot often chase invoices by email.",
    "Our product reads invoices and matches them before you approve."])
def test_ordinary_sentences_are_allowed(sentence):
    assert problems(f"You have 2 open AP Clerk roles [C93]. {sentence}") == []


def test_citation_after_the_full_stop_belongs_to_that_sentence():
    assert problems("You have 2 open AP Clerk roles. [C93] Worth a chat?") == []


def test_reps_never_see_citation_tags():
    assert outreach.clean("You opened in Berlin [C94]. Hi") == "You opened in Berlin. Hi"


@pytest.fixture
def dossier(conn, account):
    sid = fetcher.store_text(conn, account, "https://acme.com/careers", "careers", 1, "x")
    for i, status in ((93, "verified"), (95, "single_source")):
        conn.execute("INSERT INTO claims (id, account_id, statement, category, confidence, status) VALUES (?,?,?,?,1,?)",
                     (i, account, f'The company has {i - 91} open "AP Clerk" roles.', "hiring", status))
        conn.execute("INSERT INTO claim_sources VALUES (?,?,?)", (i, sid, "q"))
    matches = pressures.match_pressures(conn, account)
    dossier_id, path = renderer.render_dossier(conn, account, "Acme", matches)
    return dossier_id, pressures.top_angles(matches), path


def run_draft(conn, dossier, monkeypatch, bodies, verdicts):
    prompts = []

    def model(system, user, schema, *, purpose, **k):
        prompts.append((purpose, user))
        if purpose == "draft":
            return {"body": bodies.pop(0)}
        return {"problems": verdicts.pop(0)}
    monkeypatch.setattr(llm, "structured", model)
    return outreach.draft_outreach(conn, dossier[0], dossier[1]), prompts


SOUND = "I saw 2 open AP Clerk roles at Acme [C93]. Worth a chat?"


def test_only_verified_claims_reach_the_writer(conn, dossier, monkeypatch):
    draft, prompts = run_draft(conn, dossier, monkeypatch, [SOUND], [[]])
    assert draft["passed"] and "[C93]" in prompts[0][1] and "[C95]" not in prompts[0][1]
    assert draft["text"] == "I saw 2 open AP Clerk roles at Acme. Worth a chat?"


def test_failed_draft_gets_one_retry_with_reasons(conn, dossier, monkeypatch):
    draft, prompts = run_draft(conn, dossier, monkeypatch, ["I saw 40 open AP Clerk roles at Acme [C93].", SOUND], [[]])
    assert draft["passed"] and "40 is not in the cited fact" in prompts[1][1]


def test_judge_can_fail_a_draft_and_a_failed_draft_is_withheld(conn, dossier, monkeypatch):
    bad = [{"sentence": "s", "problem": "overstates", "severity": "unsupported"}]
    draft, _ = run_draft(conn, dossier, monkeypatch, [SOUND, SOUND], [bad, bad])
    assert not draft["passed"] and draft["text"] is None
    row = conn.execute("SELECT checker_passed, checker_report FROM outreach_drafts").fetchone()
    assert row["checker_passed"] == 0 and len(json.loads(row["checker_report"])) == 2


def test_dossier_flags_what_is_not_verified(dossier):
    text = dossier[2].read_text()
    assert "1 verified claims · 1 flagged" in text and "precision-audited" not in text


def reply_problems(body, message="Need pricing for 2,000 invoices a month. Do you sync with NetSuite?"):
    return outreach.check_draft(body, {0: f'They wrote: "{message}"'}, "Acme", ICP, "reply")


def test_reply_may_use_what_the_lead_wrote():
    assert reply_problems("Hi {{first_name}},\n\nYou asked for pricing at 2,000 invoices a month and whether we sync with "
                          "NetSuite [C0]. I'll bring both to a call. Would Tuesday work?\n\n{{sender_name}}") == []


def test_reply_may_repeat_their_numbers_and_need_not_cite():
    assert reply_problems("I'll bring pricing for 2,000 invoices a month to the call. Does Tuesday work?") == []
    assert reply_problems("Thanks for writing. Free to talk?") == []
    assert reply_problems("The next step is a short call, so you get a clear answer.") == []


@pytest.mark.parametrize("body,why", [
    ("You process 9,000 invoices a month [C0]. Free to talk?", "9000"),
    ("You asked about pricing [C0]. Yes, we sync with NetSuite. Free to talk?", "nobody has checked"),
    ("You asked about pricing [C0]. Your team is struggling with approvals.", "without a citation"),
    ("You asked about pricing [C0]. Acme is growing fast.", "without a citation"),
    ("You asked about pricing [C0]. It starts at $900 a month.", "no citation"),
    ("I'll bring pricing for 9,000 invoices a month.", "no citation"),
])
def test_reply_cannot_invent_or_promise(body, why):
    assert any(why in p for p in reply_problems(body)), reply_problems(body)


def test_reply_works_without_an_angle(conn, dossier, monkeypatch):
    seen = []

    def model(system, user, schema, *, purpose, **k):
        seen.append(user)
        return {"body": "You asked for a demo [C0]. Does Tuesday work?"} if purpose == "draft" else {"problems": []}
    monkeypatch.setattr(llm, "structured", model)
    draft = outreach.draft_reply(conn, dossier[0], [], {"title": "CFO", "message": "Can I get a\ndemo?"})
    assert draft["passed"] and draft["channel"] == "reply" and draft["text"] == "You asked for a demo. Does Tuesday work?"
    assert 'They wrote: "Can I get a demo?"' in seen[0]


def test_reply_gets_verified_facts_only(conn, dossier, monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "structured", lambda s, u, sc, *, purpose, **k: seen.append(u) or (
        {"body": SOUND} if purpose == "draft" else {"problems": []}))
    outreach.draft_reply(conn, dossier[0], dossier[1], {"title": "CFO", "message": "Hi"})
    assert "[C93]" in seen[0] and "[C95]" not in seen[0]
