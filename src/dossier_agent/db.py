"""SQLite bootstrap, migrations and connection helper."""

from __future__ import annotations

import re
import sqlite3

from . import config

# Columns added after v0.1. Applied to existing databases so nobody has to delete
# their cache to upgrade. New databases get them from schema.sql directly.
_ADDED_COLUMNS = {
    "sources": {
        "published_date": "TEXT",
        "extraction_key": "TEXT",
        "rejected_reason": "TEXT",
    },
}


def get_connection(db_path=None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or config.DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn) -> set[str]:
    return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _table_sql(name: str, schema_sql: str) -> str:
    return re.search(rf"CREATE TABLE {name} \(.*?\n\);", schema_sql, re.S)[0]


def _migrate(conn: sqlite3.Connection, schema_sql: str) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    if "profile_facts" not in _tables(conn):
        conn.execute(_table_sql("profile_facts", schema_sql))
    drafts = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'outreach_drafts'").fetchone()
    if drafts and "'reply'" not in drafts["sql"]:  # SQLite cannot alter a CHECK, so the table is rebuilt
        columns = ", ".join(r["name"] for r in conn.execute("PRAGMA table_info(outreach_drafts)"))
        conn.execute("ALTER TABLE outreach_drafts RENAME TO outreach_drafts_old")
        conn.execute(_table_sql("outreach_drafts", schema_sql))
        conn.execute(f"INSERT INTO outreach_drafts ({columns}) SELECT {columns} FROM outreach_drafts_old")
        conn.execute("DROP TABLE outreach_drafts_old")
    conn.commit()


def bootstrap(db_path=None, schema_path=None) -> sqlite3.Connection:
    """Opens the database, creating it from schema.sql or upgrading it as needed."""
    db_path = db_path or config.DB_PATH
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = (schema_path or config.SCHEMA_PATH).read_text(encoding="utf-8")
    conn = get_connection(db_path)
    if "accounts" not in _tables(conn):
        conn.executescript(schema_sql)
        conn.commit()
    else:
        _migrate(conn, schema_sql)
    return conn


def get_or_create_account(conn: sqlite3.Connection, name: str, domain: str,
                          filings_jurisdiction: str = "NONE", icp_version: str | None = None) -> int:
    """Accounts are keyed by domain: two companies can share a name, not a domain."""
    row = conn.execute("SELECT id FROM accounts WHERE lower(domain) = lower(?)", (domain,)).fetchone()
    if row:
        conn.execute("UPDATE accounts SET icp_version = ? WHERE id = ?", (icp_version, row["id"]))
        conn.commit()
        return row["id"]
    cur = conn.execute(
        "INSERT INTO accounts (name, domain, filings_jurisdiction, icp_version) VALUES (?, ?, ?, ?)",
        (name, domain, filings_jurisdiction, icp_version),
    )
    conn.commit()
    return cur.lastrowid
