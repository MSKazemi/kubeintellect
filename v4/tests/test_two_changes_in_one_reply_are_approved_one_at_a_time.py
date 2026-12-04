"""On the default graph, several changes in one model reply are approved one at a time.

Each parallel tool call holds its own approval interrupt, and the server resumed with a single value.
LangGraph rejects that ("multiple pending interrupts"), so every reply failed, including "no" and any
later message: nothing ran and the session was stuck. Reproduced through the real server on 2.8.0 and
`main`, 2026-12-04.

The graph is the real default one, driven through `stream_events`. Only the model and the two context
steps are replaced.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import app.agent.workflow as wf
import pytest
from app.agent.nodes import coordinator as co
from app.core.config import settings
from app.tools import kubectl_tool as kt
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver

SCALE = "kubectl scale deployment web -n shop --replicas=3"
RESTART = "kubectl rollout restart deployment web -n shop"
LABEL = "kubectl label deployment web -n shop tier=web"


class _Model(BaseChatModel):
    """Asks for `commands` in one reply; once their results are in, answers."""

    commands: list[str]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        asked = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
        if any(isinstance(m, ToolMessage) for m in messages[asked:]):
            reply = AIMessage(content="done")
        else:
            reply = AIMessage(
                content="",
                tool_calls=[
                    {"name": "run_kubectl", "args": {"command": c}, "id": uuid.uuid4().hex} for c in self.commands
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=reply)])


@pytest.fixture
def ran(mocker):
    calls: list[str] = []

    def fake_run(argv, *args, **kwargs):
        calls.append(" ".join(argv))
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    mocker.patch.object(kt.subprocess, "run", fake_run)
    mocker.patch.object(kt, "_capture_rollback_point", lambda *a, **k: None)
    return calls


def times(calls: list[str], command: str) -> int:
    tail = command.removeprefix("kubectl ")
    return sum(1 for c in calls if c.endswith(tail))


def changes(calls: list[str]) -> list[str]:
    """Everything run except reads (some follow an answer)."""
    return [c for c in calls if " get " not in c]


class _Session:
    def __init__(self, mocker, *commands: str):
        async def nothing(state):
            return {}

        mocker.patch.object(wf, "memory_loader", nothing)
        mocker.patch.object(wf, "context_fetcher", nothing)
        mocker.patch.object(co, "get_coordinator_llm", lambda: _Model(commands=list(commands)))
        self.graph = wf.build_graph().compile(checkpointer=MemorySaver())
        mocker.patch.object(wf, "get_graph", mocker.AsyncMock(return_value=self.graph))
        self.id = uuid.uuid4().hex

    async def say(self, text: str) -> str | None:
        """Send a message; return the command awaiting approval, if any."""
        asked = [
            event["data"]["command"]
            async for event in wf.stream_events(text, self.id, user_id="u", user_role="admin")
            if event["event"] == "on_hitl_interrupt"
        ]
        return asked[0] if asked else None

    async def answer(self) -> str:
        state = await self.graph.aget_state({"configurable": {"thread_id": self.id}})
        return str(state.values["messages"][-1].content)


async def test_yes_runs_only_the_command_that_was_shown(ran, mocker):
    chat = _Session(mocker, SCALE, RESTART)
    shown = await chat.say("scale and restart")

    following = await chat.say("yes")

    assert {shown, following} == {SCALE, RESTART}
    assert (times(ran, shown), times(ran, following)) == (1, 0)


async def test_approving_each_in_turn_runs_each_exactly_once(ran, mocker):
    chat = _Session(mocker, SCALE, RESTART, LABEL)
    shown = [await chat.say("scale, restart and label")]
    shown.append(await chat.say("yes"))
    shown.append(await chat.say("yes"))

    assert await chat.say("yes") is None

    assert sorted(shown) == sorted([SCALE, RESTART, LABEL])
    assert [times(ran, c) for c in (SCALE, RESTART, LABEL)] == [1, 1, 1]
    assert await chat.answer() == "done"


async def test_refusing_the_second_keeps_the_first_and_stops_there(ran, mocker):
    chat = _Session(mocker, SCALE, RESTART, LABEL)
    first = await chat.say("scale, restart and label")
    await chat.say("yes")

    assert await chat.say("no") is None

    assert len(changes(ran)) == 1 and times(ran, first) == 1
    assert await chat.answer() == "done"


@pytest.mark.parametrize("reply", ["no", "wait, what will that do?"])
async def test_anything_but_a_yes_refuses_every_waiting_change(ran, mocker, reply):
    chat = _Session(mocker, SCALE, RESTART)
    await chat.say("scale and restart")

    assert await chat.say(reply) is None

    assert changes(ran) == []
    assert await chat.answer() == "done"


async def test_approve_all_where_enabled_runs_each_once(ran, mocker):
    mocker.patch.object(settings, "AUTO_APPROVE_ENABLED", True)
    chat = _Session(mocker, SCALE, RESTART)
    await chat.say("scale and restart")

    assert await chat.say("approve all") is None

    assert [times(ran, c) for c in (SCALE, RESTART)] == [1, 1]


async def test_an_effect_guard_token_goes_to_the_command_that_was_shown(ran, mocker):
    mocker.patch.object(settings, "SELF_GOVERN_ENABLED", True)
    waiting = [
        SimpleNamespace(id=name * 32, value={"type": "hitl", "command": name, "approval_token": f"token-{name}"})
        for name in ("a", "b")
    ]
    state = SimpleNamespace(tasks=[SimpleNamespace(interrupts=waiting)])

    assert wf._resume_for(True, state) == {"a" * 32: {"approved": True, "approval_token": "token-a"}}
    assert wf._resume_for(False, state) == {"a" * 32: False, "b" * 32: False}


async def test_a_single_change_still_works(ran, mocker):
    chat = _Session(mocker, SCALE)
    assert await chat.say("scale") == SCALE

    assert await chat.say("yes") is None

    assert times(ran, SCALE) == 1
    assert await chat.answer() == "done"
