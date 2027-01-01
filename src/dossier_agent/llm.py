"""One function for every model call: a prompt and a JSON schema in, a dict out.

Anthropic is the default. Answers come back through structured outputs
(`output_config.format`): current Claude models reject a forced `tool_choice`,
which is how this module used to get JSON. Ollama is the offline option and uses
its own schema-constrained `format`.

Every Claude call passes through the spend ledger first (see spend.py).
"""

from __future__ import annotations

import json
import logging
import threading

import httpx

from . import config, spend

logger = logging.getLogger("dossier_agent.llm")

_client = None
_client_lock = threading.Lock()
_ledger: spend.Ledger | None = None


class LLMError(RuntimeError):
    """The model returned nothing usable (refusal, truncation, schema failure)."""


def ledger() -> spend.Ledger:
    global _ledger
    if _ledger is None:
        _ledger = spend.Ledger(config.BUDGET_USD, config.LEDGER_PATH or None)
    return _ledger


def reset_ledger(ceiling_usd: float | None = None) -> spend.Ledger:
    """Starts a fresh per-run ledger. A shared ledger file keeps its history."""
    global _ledger
    _ledger = spend.Ledger(
        config.BUDGET_USD if ceiling_usd is None else ceiling_usd, config.LEDGER_PATH or None)
    return _ledger


def _anthropic_client():
    global _client
    with _client_lock:
        if _client is None:
            from anthropic import Anthropic

            key = config.anthropic_api_key()
            if not key:
                raise LLMError(
                    "ANTHROPIC_API_KEY is not set. Copy .env.example to .env and fill it in, "
                    "or use --provider ollama to run a local model."
                )
            _client = Anthropic(api_key=key, max_retries=4)
        return _client


MAX_PAUSES = 4  # a server-tool turn can pause and ask to be resumed


def _anthropic(system, user, schema, *, model, max_tokens, effort, tools, purpose, reserve_usd):
    client = _anthropic_client()
    messages = [{"role": "user", "content": user}]
    attempts_left, pauses = 2, 0
    while True:
        held = ledger().reserve(model, len(system) + len(str(messages)), max_tokens, reserve_usd)
        try:
            # Each step of a server-tool loop re-reads everything before it, so cache the prefix.
            kwargs = {"tools": tools, "cache_control": {"type": "ephemeral"}} if tools else {}
            response = client.messages.create(
                model=model, max_tokens=max_tokens, system=system, messages=messages,
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
                **kwargs,
            )
            usd = ledger().record(model, response.usage, purpose)
        finally:
            ledger().release(held)
        logger.debug("%s: %s %s $%.4f", purpose, model, response.stop_reason, usd)

        reason = response.stop_reason
        if reason == "end_turn":
            texts = [b.text for b in response.content if b.type == "text"]
            if not texts:
                raise LLMError(f"{purpose}: {model} ended its turn without an answer")
            return json.loads(texts[-1])
        if reason == "pause_turn" and pauses < MAX_PAUSES:
            pauses += 1
            messages = [*messages, {"role": "assistant", "content": response.content}]
            continue
        attempts_left -= 1
        if attempts_left and reason == "max_tokens":
            max_tokens = min(max_tokens * 2, 20_000)
            messages = messages[:1]
            continue
        if attempts_left and reason == "schema_enforcement_failed":
            messages = messages[:1]
            continue
        raise LLMError(f"{purpose}: {model} stopped with {reason!r}, no usable output")


def _ollama(system, user, schema, *, purpose):
    payload = {
        "model": config.OLLAMA_MODEL, "stream": False, "format": schema,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": 0},
    }
    for attempt in (1, 2):
        try:
            resp = httpx.post(
                f"{config.OLLAMA_BASE_URL}/api/chat", json=payload, timeout=config.OLLAMA_TIMEOUT_SECONDS)
            resp.raise_for_status()
            return json.loads(resp.json()["message"]["content"])
        except httpx.ConnectError as exc:
            raise LLMError(
                f"Could not reach Ollama at {config.OLLAMA_BASE_URL}. Is `ollama serve` running?") from exc
        except httpx.TimeoutException as exc:
            if attempt == 2:
                raise LLMError(f"{purpose}: ollama timed out twice") from exc
            logger.warning("ollama timed out, retrying once")
        except (httpx.HTTPStatusError, KeyError, json.JSONDecodeError) as exc:
            raise LLMError(f"{purpose}: ollama returned no usable output ({exc})") from exc


def structured(
    system: str, user: str, schema: dict, *, model: str, purpose: str, max_tokens: int = 8_000,
    effort: str = "low", tools: list[dict] | None = None, provider: str | None = None,
    reserve_usd: float = 0.0,
) -> dict:
    """Returns a dict matching `schema`, or raises LLMError / BudgetExceeded."""
    provider = (provider or config.LLM_PROVIDER).lower()
    if provider == "anthropic":
        return _anthropic(system, user, schema, model=model, max_tokens=max_tokens, effort=effort,
                          tools=tools, purpose=purpose, reserve_usd=reserve_usd)
    if provider == "ollama":
        if tools:
            raise LLMError(f"{purpose}: web research needs the anthropic provider")
        return _ollama(system, user, schema, purpose=purpose)
    raise ValueError(f"Unknown LLM provider {provider!r} (expected 'anthropic' or 'ollama')")
