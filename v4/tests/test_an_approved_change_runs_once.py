"""On the Cortex graph, a change that has run is never run again by a later approval.

All the calls of one model reply ran inside one graph step. LangGraph repeats the whole step when it
resumes from an interrupt, so approving the second change of a batch re-ran the first one.
Confirmed 2026-12-03 with the real gate: `[scale, rollout restart]`, both approved, scaled twice.

The graph under test is the real one, with its real edges. Only the model and the context steps are
replaced.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest import mock

import pytest
from app.agent.state import PlanStep
from app.cortex import graph as cx
from app.tools import kubectl_tool as kt
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

SCALE = "kubectl scale deployment web -n shop --replicas=3"
RESTART = "kubectl rollout restart deployment web -n shop"
DELETE_NS = "kubectl delete namespace shop-old"
READ = "kubectl get deployment web -n shop"


@pytest.fixture
def ran(mocker):
    calls: list[str] = []

    def fake_run(argv, *args, **kwargs):
        calls.append(" ".join(argv))
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    mocker.patch.object(kt.subprocess, "run", fake_run)
    mocker.patch.object(kt, "_capture_rollback_point", lambda *a, **k: None)
    mocker.patch.object(cx, "emit", new=mock.AsyncMock())
    return calls


def times(calls: list[str], command: str) -> int:
    tail = command.removeprefix("kubectl ")
    return sum(1 for c in calls if c.endswith(tail))


def graph(mocker, *commands: str):
    """The real Cortex graph; the model asks for `commands` in one reply, then stops."""
    batch = AIMessage(
        content="",
        tool_calls=[
            {"name": "run_kubectl", "args": {"command": c}, "id": uuid.uuid4().hex}
            for c in commands
        ],
    )
    script = iter([batch, AIMessage(content="EVIDENCE_COMPLETE")])
    plan = [
        PlanStep(description="act", status="in_progress"),
        PlanStep(description="check", status="pending"),
    ]

    async def nothing(state):
        return {}

    async def triage(state):
        return {
            "triage_mode": "investigate",
            "investigation_plan": list(plan),
            "plan_cursor": 0,
        }

    async def gather_llm(state):
        return {"messages": [next(script)]}

    async def synthesize(state):
        return {"messages": [AIMessage(content="answer")]}

    for name, node in [
        ("memory_loader", nothing),
        ("context_fetcher", nothing),
        ("triage", triage),
        ("gather_llm", gather_llm),
        ("synthesize", synthesize),
        ("remember", nothing),
    ]:
        mocker.patch.object(cx, name, node)
    return cx.build_cortex_graph().compile(checkpointer=MemorySaver())


async def converse(app, *answers: bool, **configurable):
    """Send one message, then answer each approval prompt in turn. Returns the state and the prompts."""
    config = {
        "configurable": {
            "thread_id": uuid.uuid4().hex,
            "user_role": "admin",
            **configurable,
        }
    }
    state = {
        "messages": [HumanMessage(content="go")],
        "session_id": "s",
        "user_role": "admin",
    }
    out = await app.ainvoke(state, config)
    prompts: list[str] = []
    queue = list(answers)
    while "__interrupt__" in out:
        (pending,) = out["__interrupt__"]
        prompts.append(pending.value["command"])
        out = await app.ainvoke(Command(resume=queue.pop(0)), config)
    assert queue == [], "fewer prompts than answers"
    return out, prompts


def results(out) -> list[ToolMessage]:
    return [m for m in out["messages"] if isinstance(m, ToolMessage)]


async def test_two_approved_changes_each_run_once(ran, mocker):
    out, prompts = await converse(graph(mocker, SCALE, RESTART), True, True)

    assert prompts == [SCALE, RESTART]
    assert (times(ran, SCALE), times(ran, RESTART)) == (1, 1)
    assert out["messages"][-1].content == "answer"


async def test_refusing_the_second_change_does_not_repeat_the_first(ran, mocker):
    out, prompts = await converse(graph(mocker, SCALE, RESTART), True, False)

    assert prompts == [SCALE, RESTART]
    assert (times(ran, SCALE), times(ran, RESTART)) == (1, 0)


async def test_a_change_between_reads_runs_once_and_every_call_is_answered_once(
    ran, mocker
):
    out, _ = await converse(graph(mocker, READ, SCALE, READ, RESTART), True, True)

    assert (times(ran, SCALE), times(ran, RESTART)) == (1, 1)
    ids = [m.tool_call_id for m in results(out)]
    assert len(ids) == len(set(ids)) == 4


async def test_the_plan_advances_once_for_the_whole_batch(ran, mocker):
    out, _ = await converse(graph(mocker, SCALE, RESTART), True, True)

    assert out["plan_cursor"] == 1
    assert out["investigation_plan"][0].status == "done"


async def test_an_unattended_change_is_not_repeated_by_a_later_prompt(ran, mocker):
    # Auto-approve runs the scale with nobody asked; deleting a namespace always asks.
    _, prompts = await converse(graph(mocker, SCALE, DELETE_NS), True, hitl_bypass=True)

    assert prompts == [DELETE_NS]
    assert (times(ran, SCALE), times(ran, DELETE_NS)) == (1, 1)


async def test_a_batch_of_reads_still_runs_as_one_step(ran, mocker):
    app = graph(mocker, READ, READ, READ)
    config = {"configurable": {"thread_id": "reads", "user_role": "admin"}}
    state = {
        "messages": [HumanMessage(content="go")],
        "session_id": "s",
        "user_role": "admin",
    }

    steps = [name async for update in app.astream(state, config) for name in update]

    assert steps.count("gather_tools") == 1
