"""SQLite bootstrap + connection helper. Executes schema.sql verbatim (Phase 1: do not modify it)."""

import sqlite3

from . import config


def get_connection(db_path=None) -> sqlite3.Connection:
    db_path = db_path or config.DB_PATH
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def bootstrap(db_path=None, schema_path=None) -> sqlite3.Connection:
    """Create data/dossier.db from schema.sql if it doesn't already have tables."""
    db_path = db_path or config.DB_PATH
    schema_path = schema_path or config.SCHEMA_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='accounts'"
    ).fetchone()
    if row is None:
        conn.executescript(schema_path.read_text(encoding="utf-8"))
        conn.commit()
    return conn


def get_or_create_account(conn: sqlite3.Connection, name: str, domain: str,
                           filings_jurisdiction: str = "NONE", icp_version: str | None = None) -> int:
    row = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO accounts (name, domain, filings_jurisdiction, icp_version) VALUES (?, ?, ?, ?)",
        (name, domain, filings_jurisdiction, icp_version),
    )
    conn.commit()
    return cur.lastrowid
