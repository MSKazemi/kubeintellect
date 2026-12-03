"""The Cortex graph's final-answer request must end with a user or tool turn.

Current Claude models answer a request that ends with an assistant message with
`400 This model does not support assistant message prefill`. The gather loop ends with
exactly that: the model's own closing reply. On the released 2.8.0 this failed every
investigation that reached its final answer (live run, 2026-12-03).
"""
from __future__ import annotations

import pytest
from app.cortex import graph as cx
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage

QUESTION = HumanMessage(content="why is my pod crashing?")
CALL = AIMessage(content="", tool_calls=[{"name": "run_kubectl", "args": {"command": "get pods"}, "id": "c1"}])
RESULT = ToolMessage(tool_call_id="c1", content="faulty-app   0/1   Error")


class RefusesPrefill:
    """Stands in for the synthesis model, refusing what the real provider refuses."""

    def __init__(self) -> None:
        self.sent: list = []

    async def astream(self, messages, config):
        self.sent = list(messages)
        if isinstance(messages[-1], AIMessage):
            raise ValueError("400 This model does not support assistant message prefill.")
        yield AIMessageChunk(content="the answer")


async def _synthesize(mocker, messages):
    llm = RefusesPrefill()
    mocker.patch("app.cortex.models.get_synthesis_llm", return_value=llm)
    mocker.patch.object(cx, "emit")
    state = {"messages": messages, "session_id": "s1", "investigation_plan": [], "triage_mode": "investigate"}
    return llm, await cx.synthesize(state, {})


@pytest.mark.parametrize("closing_reply", [
    "EVIDENCE_COMPLETE",
    "Read-only investigation fan-out complete. Evidence:\n\nfaulty-app exits 1",
])
async def test_a_finished_gather_loop_gets_an_answer(mocker, closing_reply):
    llm, out = await _synthesize(mocker, [QUESTION, CALL, RESULT, AIMessage(content=closing_reply)])

    assert out["messages"][-1].content == "the answer"
    assert isinstance(llm.sent[-1], HumanMessage)
    # The model's closing reply is still there to read; it is only no longer last.
    assert llm.sent[-2].content == closing_reply


async def test_the_added_turn_is_not_stored_in_the_conversation(mocker):
    # Stored, it would be "the last thing the user said" to everything that reads the history.
    _, out = await _synthesize(mocker, [QUESTION, CALL, RESULT, AIMessage(content="EVIDENCE_COMPLETE")])

    assert [type(m) for m in out["messages"]] == [AIMessage]


@pytest.mark.parametrize("messages", [[QUESTION], [QUESTION, CALL, RESULT]])
async def test_nothing_is_added_when_the_request_already_ends_properly(mocker, messages):
    llm, _ = await _synthesize(mocker, messages)

    assert isinstance(llm.sent[0], SystemMessage)
    assert llm.sent[1:] == messages
