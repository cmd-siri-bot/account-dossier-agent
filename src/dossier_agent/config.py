"""Environment/config loading. No dependency on python-dotenv: parses .env by hand."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path = PROJECT_ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

SCHEMA_PATH = PROJECT_ROOT / "schema.sql"
DEMO_COMPANIES_PATH = PROJECT_ROOT / "demo_companies.yaml"
ICP_PATH = Path(os.environ.get("DOSSIER_ICP_PATH") or PROJECT_ROOT / "icp.yaml")
DB_PATH = Path(os.environ.get("DOSSIER_DB_PATH") or PROJECT_ROOT / "data" / "dossier.db")
OUT_DIR = Path(os.environ.get("DOSSIER_OUT_DIR") or PROJECT_ROOT / "out")

# --- Models ------------------------------------------------------------------
# One model per job, because the jobs differ: extraction is high-volume and
# checked by code, research and writing are low-volume and need judgment.
# Setting ANTHROPIC_MODEL overrides all three.
_ALL = os.environ.get("ANTHROPIC_MODEL")
EXTRACT_MODEL = os.environ.get("DOSSIER_EXTRACT_MODEL") or _ALL or "claude-haiku-5-5"
RESEARCH_MODEL = os.environ.get("DOSSIER_RESEARCH_MODEL") or _ALL or "claude-sonnet-5-6"
WRITE_MODEL = os.environ.get("DOSSIER_WRITE_MODEL") or _ALL or "claude-sonnet-5-6"

# "anthropic" (default) or "ollama" (local, no API key, no web research).
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "anthropic").lower()
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")
OLLAMA_TIMEOUT_SECONDS = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "240"))

# --- Spend -------------------------------------------------------------------
# Hard ceiling per run. A call that could cross it is refused before it is sent.
BUDGET_USD = float(os.environ.get("DOSSIER_BUDGET_USD", "1.50"))
# Optional ledger file. When set, the ceiling applies to everything in the file,
# so several runs (or several tools) can share one budget.
LEDGER_PATH = os.environ.get("LLM_LEDGER_PATH", "")

# --- Fetching ----------------------------------------------------------------
# Identifies the client without publishing anyone's contact details. The SEC asks
# automated clients to include contact information: set DOSSIER_USER_AGENT to your own.
USER_AGENT = os.environ.get(
    "DOSSIER_USER_AGENT", "Mozilla/5.0 (compatible; account-research-bot/1.0)"
)
REQUEST_INTERVAL_SECONDS = 1.0
FETCH_TIMEOUT_SECONDS = 15.0
MAX_SOURCE_CHARS = {"anthropic": 120_000, "ollama": 15_000}
MAX_RESEARCH_SOURCES = int(os.environ.get("DOSSIER_MAX_RESEARCH_SOURCES", "8"))
EXTRACT_WORKERS = int(os.environ.get("DOSSIER_EXTRACT_WORKERS", "5"))
TEMPLATE_VERSION = "1.0"


def anthropic_api_key() -> str:
    """Read at call time so a key set after import is still picked up."""
    return os.environ.get("ANTHROPIC_API_KEY", "")
