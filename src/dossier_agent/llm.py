"""Provider-agnostic tool-calling.

Default provider is Anthropic (per spec, claude-sonnet-4-6). LLM_PROVIDER=ollama
switches to a local model via Ollama's REST API (no API key needed) — useful for
offline dev or when no Anthropic key is on hand.

_call_anthropic_tool/_call_ollama_tool are generic: given a system prompt, user
content, and a tool schema, they return the tool's parsed input dict. Both
claim extraction (extractor.py) and outreach drafting (outreach.py) build on
top of these rather than duplicating the provider-dispatch logic.
"""

from __future__ import annotations

import json
import logging

import httpx

from . import config

logger = logging.getLogger("dossier_agent.llm")

CATEGORIES = [
    "profile", "product", "financial", "hiring", "leadership",
    "news_event", "risk_factor", "tech_stack", "competitive", "other",
]

SYSTEM_PROMPT = f"""You are a careful research analyst extracting factual claims about a company \
from one webpage at a time, for a sales-intelligence dossier.

Rules:
- Only extract claims directly stated or clearly implied by THIS page's text.
- Each evidence_quote must be an EXACT, verbatim substring of the page text provided \
(same wording, casing, and punctuation) — it will be programmatically checked and \
rejected if it does not match exactly.
- Prefer specific, checkable facts (what the company does, who it serves, business \
model, size/scale, open roles, leadership, technology mentioned) over marketing fluff.
- Write each statement as one normalized, third-person sentence.
- category must be exactly one of: {", ".join(CATEGORIES)}.
- For a careers page, extract one claim per distinct open role or hiring theme \
(e.g. "posts multiple open finance/accounting roles"), category=hiring.
- confidence reflects how directly the page supports the statement (1.0 = stated \
outright, 0.5 = reasonable inference from the text).
- Set as_of_date only if the page text itself states or implies a date (ISO format \
YYYY-MM-DD); otherwise omit it.
- Extract at most 15 claims. Skip navigation boilerplate, cookie notices, and legal footers.
- Always call the extract_claims tool exactly once with your findings, even if the list is short.
"""

CLAIMS_PARAMETERS = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "statement": {
                        "type": "string",
                        "description": "One normalized sentence, third person, stating the fact.",
                    },
                    "category": {"type": "string", "enum": CATEGORIES},
                    "confidence": {
                        "type": "number",
                        "description": "0.0-1.0 confidence that this statement is accurate and well-supported.",
                    },
                    "as_of_date": {
                        "type": "string",
                        "description": "ISO date (YYYY-MM-DD) this fact was true as of, if determinable. Omit if unknown.",
                    },
                    "evidence_quote": {
                        "type": "string",
                        "description": "A verbatim, exact substring copied from the page text that supports this claim.",
                    },
                },
                "required": ["statement", "category", "confidence", "evidence_quote"],
            },
        }
    },
    "required": ["claims"],
}

TOOL_NAME = "extract_claims"
TOOL_DESCRIPTION = "Record atomic, evidence-backed factual claims about the company found on this page."


def _user_content(source_type: str, url: str, text: str, published_date: str | None = None) -> str:
    header = f"Source type: {source_type}\nURL: {url}"
    if published_date:
        header += f"\nPublished: {published_date}"
    truncated = text[: config.MAX_SOURCE_CHARS]
    return f"{header}\n\nPage text:\n\"\"\"\n{truncated}\n\"\"\""


def _call_anthropic_tool(
    system_prompt: str, user_content: str, tool_name: str, tool_description: str, parameters: dict
) -> dict:
    from anthropic import Anthropic

    if not config.ANTHROPIC_API_KEY:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and fill it in, "
            "or set LLM_PROVIDER=ollama to use a local model instead."
        )
    client = Anthropic(api_key=config.ANTHROPIC_API_KEY)

    response = client.messages.create(
        model=config.ANTHROPIC_MODEL,
        max_tokens=4096,
        system=system_prompt,
        tools=[{"name": tool_name, "description": tool_description, "input_schema": parameters}],
        tool_choice={"type": "tool", "name": tool_name},
        messages=[{"role": "user", "content": user_content}],
    )
    for block in response.content:
        if block.type == "tool_use" and block.name == tool_name:
            return block.input
    return {}


def _call_ollama_tool(
    system_prompt: str, user_content: str, tool_name: str, tool_description: str, parameters: dict
) -> dict:
    payload = {
        "model": config.OLLAMA_MODEL,
        "stream": False,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "tools": [{
            "type": "function",
            "function": {"name": tool_name, "description": tool_description, "parameters": parameters},
        }],
    }
    for attempt in (1, 2):
        try:
            resp = httpx.post(
                f"{config.OLLAMA_BASE_URL}/api/chat",
                json=payload,
                timeout=config.OLLAMA_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            break
        except httpx.ConnectError as exc:
            raise RuntimeError(
                f"Could not reach Ollama at {config.OLLAMA_BASE_URL}. "
                f"Is `ollama serve` running? ({exc})"
            ) from exc
        except httpx.TimeoutException:
            if attempt == 2:
                raise
            logger.warning("ollama timed out after %.0fs — retrying once", config.OLLAMA_TIMEOUT_SECONDS)

    data = resp.json()
    tool_calls = data.get("message", {}).get("tool_calls") or []
    if not tool_calls:
        logger.warning("ollama model %s returned no tool call", config.OLLAMA_MODEL)
        return {}

    args = tool_calls[0].get("function", {}).get("arguments", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            logger.warning("ollama returned unparseable tool arguments")
            return {}
    return args


def _call_tool(
    system_prompt: str, user_content: str, tool_name: str, tool_description: str,
    parameters: dict, provider: str | None = None,
) -> dict:
    provider = (provider or config.LLM_PROVIDER).lower()
    if provider == "anthropic":
        return _call_anthropic_tool(system_prompt, user_content, tool_name, tool_description, parameters)
    if provider == "ollama":
        return _call_ollama_tool(system_prompt, user_content, tool_name, tool_description, parameters)
    raise ValueError(f"Unknown LLM_PROVIDER {provider!r} (expected 'anthropic' or 'ollama')")


def extract_claims_raw(
    source_type: str, url: str, text: str, provider: str | None = None, published_date: str | None = None
) -> list[dict]:
    user_content = _user_content(source_type, url, text, published_date)
    result = _call_tool(SYSTEM_PROMPT, user_content, TOOL_NAME, TOOL_DESCRIPTION, CLAIMS_PARAMETERS, provider)
    return result.get("claims", [])


OUTREACH_TOOL_NAME = "draft_outreach"
OUTREACH_TOOL_DESCRIPTION = "Draft a short, evidence-grounded outreach message."
OUTREACH_PARAMETERS = {
    "type": "object",
    "properties": {
        "body": {
            "type": "string",
            "description": (
                "The full outreach message text. Every factual sentence about the target "
                "company must end with one or more citations like [C93] referencing the "
                "provided claim IDs. Greetings, calls to action, and sign-offs need none."
            ),
        },
    },
    "required": ["body"],
}


def draft_outreach_raw(system_prompt: str, user_content: str, provider: str | None = None) -> str:
    result = _call_tool(
        system_prompt, user_content, OUTREACH_TOOL_NAME, OUTREACH_TOOL_DESCRIPTION, OUTREACH_PARAMETERS, provider
    )
    return result.get("body", "")
