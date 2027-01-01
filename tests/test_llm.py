import importlib
from types import SimpleNamespace as NS

import pytest

from dossier_agent import llm, spend

SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


@pytest.fixture
def real(monkeypatch):
    importlib.reload(llm)  # undo the offline stub
    llm.reset_ledger(1.0)
    return llm


def reply(reason, text="{}", out=10, searches=0):
    return NS(stop_reason=reason, content=[NS(type="thinking"), NS(type="text", text=text)],
              usage=NS(input_tokens=100, output_tokens=out, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                       server_tool_use=NS(web_search_requests=searches)))


def client(monkeypatch, real, *replies):
    sent, queue = [], list(replies)
    messages = NS(create=lambda **k: sent.append(k) or queue.pop(0))
    monkeypatch.setattr(real, "_anthropic_client", lambda: NS(messages=messages))
    return sent


def call(real, **k):
    return real.structured("s", "u", SCHEMA, model="claude-sonnet-5-6", purpose="t", provider="anthropic", **k)


def test_request_uses_structured_output_not_forced_tools(monkeypatch, real):
    sent = client(monkeypatch, real, reply("end_turn", '{"a": 1}'))
    assert call(real) == {"a": 1}
    assert sent[0]["output_config"]["format"]["type"] == "json_schema"
    assert not {"tool_choice", "temperature", "thinking"} & sent[0].keys()


def test_truncated_answer_is_retried_with_more_room(monkeypatch, real):
    sent = client(monkeypatch, real, reply("max_tokens"), reply("end_turn"))
    call(real, max_tokens=1000)
    assert [s["max_tokens"] for s in sent] == [1000, 2000]


def test_paused_tool_turn_is_resumed(monkeypatch, real):
    sent = client(monkeypatch, real, reply("pause_turn"), reply("end_turn"))
    call(real, tools=[{"name": "web_search"}])
    assert [m["role"] for m in sent[1]["messages"]] == ["user", "assistant"]


@pytest.mark.parametrize("reasons", [["refusal"], ["schema_enforcement_failed"] * 2, ["max_tokens"] * 2])
def test_unusable_answers_raise(monkeypatch, real, reasons):
    client(monkeypatch, real, *map(reply, reasons))
    with pytest.raises(real.LLMError):
        call(real)


def test_call_past_the_ceiling_is_never_sent(monkeypatch, real):
    sent = client(monkeypatch, real, reply("end_turn"))
    real.reset_ledger(0.01)
    with pytest.raises(spend.BudgetExceeded):
        call(real, max_tokens=8000)
    assert sent == []


def test_cost_counts_cache_and_searches():
    usage = NS(input_tokens=1000, output_tokens=1000, cache_creation_input_tokens=1000, cache_read_input_tokens=10_000,
               server_tool_use=NS(web_search_requests=2))
    assert spend.cost_of("claude-sonnet-5-6", usage) == pytest.approx((1000 + 1250 + 1000) * 2e-6 + 0.01 + 0.02)


def test_runs_share_one_ledger_file(tmp_path):
    path = tmp_path / "ledger.jsonl"
    spend.Ledger(1.0, path).record("claude-opus-5-6", reply("x", out=40_000).usage, "a")
    with pytest.raises(spend.BudgetExceeded):
        spend.Ledger(1.0, path).reserve("claude-opus-5-6", 300, 20_000)


def test_local_provider_sends_the_schema_and_costs_nothing(monkeypatch, real):
    sent = []
    monkeypatch.setattr(real.httpx, "post", lambda url, json, timeout: sent.append(json) or NS(
        raise_for_status=lambda: None, json=lambda: {"message": {"content": '{"a": 1}'}}))
    assert real.structured("s", "u", SCHEMA, model="x", purpose="t", provider="ollama") == {"a": 1}
    assert sent[0]["format"] == SCHEMA and real.ledger().spent() == 0
