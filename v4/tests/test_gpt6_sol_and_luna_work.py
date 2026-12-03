"""GPT-6 Sol and Luna are OpenAI's named replacements for the models this server defaults to.

They call functions through Chat Completions only with `reasoning_effort="none"`
(https://developers.openai.com/api/docs/guides/latest-model/gpt-6-astra, read 2026-12-03).
Without it `langchain-openai` moves a tool-bound request to the Responses API, keeps sending
`temperature`, and returns the reply as a list of content blocks. The default graph called
`.strip()` on that list and the turn died.

Requests are intercepted at the HTTP layer; nothing leaves the machine.
"""
from __future__ import annotations

import json

import httpx
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.tools import tool

from app.agent import workflow as wf
from app.agent.nodes import coordinator as coord_mod
from app.agent.nodes import subagent as subagent_mod
from app.core import llm as llm_mod
from app.core.config import settings


@tool
def get_pods(namespace: str) -> str:
    """List pods."""
    return ""


@pytest.fixture
def openai_direct(monkeypatch):
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-offline-test")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", None)
    monkeypatch.setattr(settings, "LLM_TEMPERATURE", 0.0)


@pytest.fixture
def wire(monkeypatch):
    """Record every outgoing request and answer it in the shape of the endpoint asked."""
    seen: list[tuple[str, dict]] = []

    async def send(self, request, **kwargs):
        body = json.loads(request.content)
        seen.append((request.url.path, body))
        if request.url.path.endswith("/responses"):
            reply = {
                "id": "resp_1", "object": "response", "created_at": 0, "model": body["model"],
                "status": "completed", "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
                "output": [{
                    "type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": "fine", "annotations": []}],
                }],
            }
        else:
            reply = {
                "id": "c1", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "fine"}}],
            }
        return httpx.Response(200, json=reply, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    return seen


async def _ask(model: str):
    llm = llm_mod._make_openai(model, streaming=False).bind_tools([get_pods])
    return await llm.ainvoke("are my pods ok?")


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6-sol", "gpt-6-luna-2026-11-05"])
async def test_sol_and_luna_call_tools_through_chat_completions(openai_direct, wire, model):
    reply = await _ask(model)
    path, body = wire[0]
    assert path == "/v1/chat/completions"
    assert body["reasoning_effort"] == "none"
    assert body["temperature"] == 0.0
    assert reply.content == "fine"


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://eu.api.openai.com/v1"])
async def test_naming_openais_own_url_changes_nothing(openai_direct, wire, monkeypatch, url):
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", url)
    await _ask("gpt-6-luna")
    assert wire[0][1]["reasoning_effort"] == "none"


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-4o-mini", "gpt-6-astra", "gpt-6.1-sol"])
async def test_other_models_are_sent_as_before(openai_direct, wire, model):
    await _ask(model)
    body = wire[0][1]
    assert "reasoning_effort" not in body and "reasoning" not in body


@pytest.mark.parametrize(
    ("provider", "url"),
    [
        ("openai", "http://litellm.internal:4000/v1"),
        ("openai", "https://api.openai.com.example.net/v1"),
        ("local", "http://localhost:11434/v1"),
        ("qwen", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    ],
)
async def test_another_server_is_not_sent_openais_parameter(openai_direct, wire, monkeypatch, provider, url):
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", url)
    await _ask("gpt-6-luna")
    body = wire[0][1]
    assert "reasoning_effort" not in body and "reasoning" not in body


# ── the default graph reads a reply that arrives as content blocks ────────────

def _blocks(text: str) -> list:
    return [{"type": "text", "text": text}]


async def test_the_coordinator_routes_on_a_block_reply(monkeypatch):
    async def answer(state, config=None):
        return {"messages": [AIMessage(content=_blocks("RCA_REQUIRED"))]}

    monkeypatch.setattr(coord_mod, "_direct_answer", answer)
    state = {"messages": [HumanMessage(content="why is it down?")], "session_id": "s-blocks"}
    assert await coord_mod.coordinator(state, config={}) == {"rca_required": True}


async def test_a_specialist_finding_is_parsed_from_a_block_reply(monkeypatch):
    finding = {"domain": "pod", "signals": ["CrashLoopBackOff"], "hypothesis": "bad image",
               "confidence": 0.7, "evidence": ["pod/web restarted 5 times"]}

    class _Agent:
        async def ainvoke(self, state, config=None):
            return {"messages": [AIMessage(content=_blocks(json.dumps(finding)))]}

    monkeypatch.setattr(subagent_mod, "create_react_agent", lambda llm, tools, **kw: _Agent())
    monkeypatch.setattr(subagent_mod, "get_subagent_llm", lambda: object())
    result = await subagent_mod.run_subagent({"domain": "pod", "messages": []})
    assert result.hypothesis == "bad image" and result.confidence == 0.7


def _stream(content) -> dict:
    return {"event": "on_chat_model_stream", "data": {"chunk": AIMessageChunk(content=content)}}


def test_a_streamed_block_is_sent_to_the_client_as_text():
    event = wf._translate_raw_event("s1", _stream(_blocks("hello")))
    assert event is not None and event.content == "hello"


def test_a_block_that_carries_no_text_sends_nothing():
    call = [{"type": "function_call", "name": "get_pods", "arguments": "{}", "call_id": "c", "index": 0}]
    assert wf._translate_raw_event("s1", _stream(call)) is None
