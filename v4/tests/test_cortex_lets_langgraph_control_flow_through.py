"""Cortex must not turn a LangGraph control-flow signal into a tool error (AGENTS.md, invariant 7).

`GraphInterrupt`, `ParentCommand` and `GraphDrained` share the `GraphBubbleUp` base class. The
Cortex tool loop re-raised only the first, so the other two reached the model as ordinary failures.
"""
from __future__ import annotations

import pytest
from app.core.config import settings
from app.cortex import graph as cx
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphDrained, ParentCommand
from langgraph.types import Command

SIGNALS = [
    ParentCommand(Command(graph=Command.PARENT, goto="elsewhere")),
    GraphDrained("shutting down"),
]
IDS = [type(s).__name__ for s in SIGNALS]


def _write(call_id: str = "c1") -> AIMessage:
    return AIMessage(content="", tool_calls=[
        {"name": "run_kubectl", "args": {"command": "delete pod x -n shop"}, "id": call_id},
    ])


@pytest.mark.parametrize("signal", SIGNALS, ids=IDS)
async def test_the_tool_loop_lets_the_signal_through(mocker, signal):
    mocker.patch.object(cx, "emit")
    tool = mocker.AsyncMock()
    tool.ainvoke.side_effect = signal
    mocker.patch.dict(cx._TOOLS_BY_NAME, {"run_kubectl": tool})
    state = {"messages": [_write()], "session_id": "s1", "investigation_plan": []}

    with pytest.raises(type(signal)):
        await cx.gather_tools(state, {})


@pytest.mark.parametrize("signal", SIGNALS, ids=IDS)
async def test_the_read_after_a_change_lets_the_signal_through(mocker, signal):
    mocker.patch.object(cx, "emit")
    mocker.patch.object(settings, "KI_POST_CHANGE_SETTLE_SECONDS", 1)
    mocker.patch.object(cx.asyncio, "sleep")
    read = mocker.patch.object(cx, "run_kubectl")
    read.ainvoke = mocker.AsyncMock(side_effect=signal)
    state = {"messages": [HumanMessage(content="fix it"), _write()], "session_id": "s1"}

    with pytest.raises(type(signal)):
        await cx._read_after_change(state, {})
