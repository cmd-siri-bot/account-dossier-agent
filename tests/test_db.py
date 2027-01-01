import sqlite3

from dossier_agent import config, db


def test_old_database_is_upgraded_without_losing_anything(tmp_path):
    """A v0.1 file: no dates on sources, no profile table, no reply channel."""
    path = tmp_path / "old.db"
    schema = config.SCHEMA_PATH.read_text()
    old = sqlite3.connect(path)
    old.executescript(schema.replace(",'reply'", ""))
    old.execute("DROP TABLE profile_facts")
    for column in ("published_date", "extraction_key", "rejected_reason"):
        old.execute(f"ALTER TABLE sources DROP COLUMN {column}")
    old.execute("INSERT INTO accounts (id, name, domain) VALUES (1, 'Acme', 'acme.com')")
    old.execute("INSERT INTO dossiers (id, account_id, file_number, template_version, markdown) VALUES (1, 1, 'F', '1', 'x')")
    old.execute("INSERT INTO outreach_drafts (dossier_id, channel, body) VALUES (1, 'email', 'kept')")
    old.commit()
    old.close()

    for _ in range(2):  # the second time there is nothing to do
        conn = db.bootstrap(path)
        conn.close()
    conn = db.bootstrap(path)
    assert conn.execute("SELECT body FROM outreach_drafts").fetchone()["body"] == "kept"
    conn.execute("INSERT INTO outreach_drafts (dossier_id, channel, body) VALUES (1, 'reply', 'new')")
    conn.execute("SELECT published_date, extraction_key, rejected_reason FROM sources")
    conn.execute("SELECT * FROM profile_facts")
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    conn.close()
