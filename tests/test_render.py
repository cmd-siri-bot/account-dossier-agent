from dossier_agent import fetcher, renderer


def add(conn, account, sid, n, statement, as_of=None, category="profile"):
    conn.execute("INSERT INTO claims (id, account_id, statement, category, confidence, status, as_of_date) "
                 "VALUES (?,?,?,?,1,'verified',?)", (n, account, statement, category, as_of))
    conn.execute("INSERT INTO claim_sources VALUES (?,?,?)", (n, sid, "the quote"))


def test_front_page_and_appendix_together_show_every_claim_once(conn, account):
    sid = fetcher.store_text(conn, account, "https://acme.com", "website", 1, "x")
    for n in range(1, 31):
        add(conn, account, sid, n, f"Fact number {n}")
    _, path = renderer.render_dossier(conn, account, "Acme", [], key_ids={2, 4})
    body = path.read_text().split("## REFERENCES")[0]
    front, more = body.split("## 07 · MORE FACTS")
    assert "[C2]" in front and "[C4]" in front and "[C3]" not in front and "[C3]" in more
    assert all(body.count(f"[C{n}]") == 1 for n in range(1, 31))


def test_dates_are_shown_only_as_precisely_as_they_are_known(conn, account):
    sid = fetcher.store_text(conn, account, "https://acme.com", "website", 1, "x")
    add(conn, account, sid, 1, "Acme launched payouts", "2021-01-01")
    add(conn, account, sid, 2, "Acme opened in Ohio in 2022", "2022-01-01")
    add(conn, account, sid, 3, "Acme has 90 employees", "2026-03-04")
    text = renderer.render_dossier(conn, account, "Acme", [])[1].read_text()
    assert "Acme launched payouts (2021) [C1]" in text and "Ohio in 2022 [C2]" in text
    assert "90 employees (2026-03-04) [C3]" in text
