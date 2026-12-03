"""A "no" at the approval gate is final for the rest of that turn.

Seen live on 2026-12-03: after "no", the model read the cluster back and asked for the same change
again, twice, and no answer arrived. A replay of that step with the tool's old reply, "Action
cancelled by user.", also had the model report that the refused change had succeeded.

Both graphs run here with the real gate, a scripted model and a recorded `kubectl` process.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest import mock

import pytest
from app.cortex import graph as cx
from app.tools import kubectl_tool as kt
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import create_react_agent
from langgraph.types import Command

SCALE = "kubectl scale deployment web -n shop --replicas=3"
RESTART = "kubectl rollout restart deployment web -n shop"
READ = "kubectl get deployment web -n shop"


def asks(*commands: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": "run_kubectl", "args": {"command": c}, "id": uuid.uuid4().hex}
            for c in commands
        ],
    )


def says(text: str = "done") -> AIMessage:
    return AIMessage(content=text)


class _Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _cortex(script):
    """The Cortex tool node, driven by a scripted gather step."""
    replies = iter(script)

    def model(state):
        return {"messages": [next(replies)]}

    builder = StateGraph(cx.CortexState)
    builder.add_node("model", model)
    builder.add_node("gather_tools", cx.gather_tools)
    builder.add_edge(START, "model")
    builder.add_conditional_edges(
        "model", lambda s: "gather_tools" if s["messages"][-1].tool_calls else END
    )
    builder.add_edge("gather_tools", "model")
    return builder.compile(checkpointer=MemorySaver())


def _react(script):
    from app.agent.tool_execution import fault_isolated_tool_node

    return create_react_agent(
        _Model(responses=script),
        tools=fault_isolated_tool_node([kt.run_kubectl]),
        checkpointer=MemorySaver(),
    )


@pytest.fixture
def ran(mocker):
    """Every `kubectl` process the gate lets through."""
    calls: list[str] = []

    def fake_run(argv, *args, **kwargs):
        calls.append(" ".join(argv))
        return SimpleNamespace(returncode=0, stdout="web   1/1\n", stderr="")

    mocker.patch.object(kt.subprocess, "run", fake_run)
    mocker.patch.object(kt, "_capture_rollback_point", lambda *a, **k: None)
    mocker.patch.object(cx, "emit", new=mock.AsyncMock())
    return calls


class _Chat:
    def __init__(self, build, script):
        self.app = build(script)
        self.config = {
            "configurable": {"thread_id": uuid.uuid4().hex, "user_role": "admin"}
        }

    async def user(self, text):
        state = {"messages": [HumanMessage(content=text)]}
        if "gather_tools" in self.app.nodes:
            state |= {
                "session_id": "s",
                "user_role": "admin",
                "investigation_plan": [],
                "plan_cursor": 0,
            }
        return await self.app.ainvoke(state, self.config)

    async def answer(self, approved):
        return await self.app.ainvoke(Command(resume=approved), self.config)


def replies(out) -> list[str]:
    return [str(m.content) for m in out["messages"] if isinstance(m, ToolMessage)]


def writes(calls) -> list[str]:
    return [c for c in calls if " scale " in c or " restart " in c]


GRAPHS = pytest.mark.parametrize("build", [_cortex, _react], ids=["cortex", "react"])


@GRAPHS
async def test_the_same_change_is_not_asked_for_again(ran, build):
    chat = _Chat(build, [asks(SCALE), asks(READ), asks(SCALE), says()])
    assert "__interrupt__" in await chat.user("scale web to 3")

    out = await chat.answer(False)

    assert "__interrupt__" not in out
    assert out["messages"][-1].content == "done"
    assert writes(ran) == []


@GRAPHS
async def test_another_change_is_blocked_too_and_reading_still_works(ran, build):
    chat = _Chat(build, [asks(SCALE), asks(RESTART), asks(READ), says()])
    await chat.user("scale web to 3")

    out = await chat.answer(False)

    assert "__interrupt__" not in out
    assert writes(ran) == []
    assert any(c.endswith("get deployment web -n shop") for c in ran)


@GRAPHS
async def test_the_model_is_told_that_nothing_ran(ran, build):
    chat = _Chat(build, [asks(SCALE), asks(RESTART), says()])
    await chat.user("scale web to 3")

    first, second = replies(await chat.answer(False))

    assert first.startswith("Action cancelled by user.") and "did not run" in first
    assert "did not run" in second and "no approval was requested" in second


@GRAPHS
async def test_the_next_message_may_ask_again(ran, build):
    chat = _Chat(build, [asks(SCALE), says(), asks(SCALE), says()])
    await chat.user("scale web to 3")
    await chat.answer(False)

    assert "__interrupt__" in await chat.user("I changed my mind, scale web to 3")
    await chat.answer(True)

    assert len(writes(ran)) == 1


@GRAPHS
async def test_an_approval_does_not_block_the_next_change(ran, build):
    chat = _Chat(build, [asks(SCALE), asks(RESTART), says()])
    await chat.user("scale web to 3, then restart it")

    assert "__interrupt__" in await chat.answer(True)
    await chat.answer(False)

    assert len(writes(ran)) == 1


async def test_one_refusal_covers_the_rest_of_the_same_cortex_batch(ran):
    chat = _Chat(_cortex, [asks(SCALE, RESTART, READ), says()])
    await chat.user("scale web to 3 and restart it")

    out = await chat.answer(False)

    assert "__interrupt__" not in out
    assert writes(ran) == []
    assert len(replies(out)) == 3
