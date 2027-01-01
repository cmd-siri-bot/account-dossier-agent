import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dossier_agent import config, db, llm, net  # noqa: E402


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    """No test may reach the network, a model, or the real database."""
    def refuse(*args, **kwargs):
        raise AssertionError(f"unexpected outside call: {args!r}")
    monkeypatch.setattr(net, "fetch", refuse)
    monkeypatch.setattr(llm, "structured", refuse)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "dossier.db")
    monkeypatch.setattr(config, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(config, "LEDGER_PATH", "")  # a shared ledger in the shell must not leak in
    llm.reset_ledger()


@pytest.fixture
def conn():
    c = db.bootstrap(":memory:")
    yield c
    c.close()


@pytest.fixture
def account(conn):
    return db.get_or_create_account(conn, "Acme", "acme.com")


@pytest.fixture
def web(monkeypatch):
    """A tiny fake web: {url: body}. Anything else is a 404."""
    pages: dict[str, str] = {}
    monkeypatch.setattr(net, "fetch", lambda url: (200, pages[url]) if url in pages else (404, None))
    return pages
