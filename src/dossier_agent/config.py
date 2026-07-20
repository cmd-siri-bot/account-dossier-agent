"""Environment/config loading. No dependency on python-dotenv — parses .env by hand."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = PROJECT_ROOT / "schema.sql"
ICP_PATH = PROJECT_ROOT / "icp.yaml"
DEMO_COMPANIES_PATH = PROJECT_ROOT / "demo_companies.yaml"
TEMPLATE_PATH = PROJECT_ROOT / "dossier_template.md"
DB_PATH = PROJECT_ROOT / "data" / "dossier.db"
OUT_DIR = PROJECT_ROOT / "out"


def _load_dotenv(path: Path = PROJECT_ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv()

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")

# LLM_PROVIDER selects the extractor backend: "anthropic" (default, per spec) or
# "ollama" (local, no API key — for dev/offline use or when no key is on hand).
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "anthropic").lower()
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.1")
OLLAMA_TIMEOUT_SECONDS = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "240"))

USER_AGENT = "account-dossier-agent/0.1 (research bot; contact: iamsirir@gmail.com)"
REQUEST_INTERVAL_SECONDS = 1.0
FETCH_TIMEOUT_SECONDS = 15.0
MAX_SOURCE_CHARS = 15000  # cap raw_text passed to the extractor
TEMPLATE_VERSION = "0.1"
