"""A Cortex turn stopped by `CORTEX_MAX_GATHER_ROUNDS` is not a finished investigation.

The ReAct graph ends such a turn with an escalation marked `ki_outcome=budget_exhausted`, which
the watchtower reads. Cortex asked the synthesis model for an ordinary answer instead and marked
nothing, so an unattended session that ran out of rounds was recorded as done. The calls it never
ran were also closed with a result that read as success, so an unrun write counted as a change.
"""
from __future__ import annotations

import pytest
from app.agent.nodes import coordinator as coord_mod
from app.autonomy import watchtower
from app.core.config import settings
from app.cortex import graph as cx
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

DIAGNOSIS = "Root cause: the image tag does not exist."


def _call(call_id: str, command: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[
        {"name": "run_kubectl", "args": {"command": command}, "id": call_id},
    ])


class _Model:
    """Replies in order; the last reply repeats."""

    def __init__(self, *replies: AIMessage) -> None:
        self.replies = list(replies)
        self.asked = 0

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages, config):
        reply = self.replies[min(self.asked, len(self.replies) - 1)]
        self.asked += 1
        return reply.model_copy(deep=True)


class _Synthesis:
    def __init__(self) -> None:
        self.asked = 0

    async def astream(self, messages, config):
        self.asked += 1
        yield AIMessageChunk(content=DIAGNOSIS)


class _Turn:
    """One turn of the compiled Cortex graph with every model and tool replaced."""

    def __init__(self, mocker, *replies: AIMessage) -> None:
        self.emitted: list = []

        async def _emit(session_id, event):
            self.emitted.append(event)

        async def _nothing(state):
            return {}

        self.tool = mocker.AsyncMock()
        self.tool.ainvoke.return_value = "pod list output"
        self.synthesis = _Synthesis()
        mocker.patch.object(cx, "emit", _emit)
        mocker.patch.object(cx, "memory_loader", _nothing)
        mocker.patch.object(cx, "context_fetcher", _nothing)
        mocker.patch.dict(cx._TOOLS_BY_NAME, {"run_kubectl": self.tool})
        mocker.patch.object(settings, "CORTEX_MAX_GATHER_ROUNDS", 2)
        mocker.patch(
            "app.cortex.models.get_triage_llm",
            return_value=_Model(AIMessage(content='{"mode": "investigate", "plan": ["look"]}')),
        )
        mocker.patch("app.cortex.models.get_specialist_llm", return_value=_Model(*replies))
        mocker.patch("app.cortex.models.get_synthesis_llm", return_value=self.synthesis)
        self.episode = mocker.patch("app.memory.episodes.write_episode", new=mocker.AsyncMock())

    async def run(self, mocker):
        graph = cx.build_cortex_graph().compile(checkpointer=MemorySaver())
        mocker.patch("app.agent.workflow.get_graph", new=mocker.AsyncMock(return_value=graph))
        return await graph.ainvoke(
            {"messages": [HumanMessage(content="why is my pod crashing?")], "session_id": "s1",
             "user_id": "u1", "user_role": "admin", "cluster_id": "c"},
            {"configurable": {"thread_id": "s1"}},
        )

    @property
    def shown(self) -> str:
        return "".join(getattr(e, "content", "") for e in self.emitted)


@pytest.mark.parametrize("self_govern", [False, True])
async def test_a_cut_off_turn_is_marked_the_way_the_react_graph_marks_it(mocker, self_govern):
    mocker.patch.object(settings, "SELF_GOVERN_ENABLED", self_govern)
    turn = _Turn(mocker, _call("c1", "get pods"), _call("c2", "get events"), _call("c3", "logs x"))

    state = await turn.run(mocker)

    last = state["messages"][-1]
    assert last.additional_kwargs["ki_outcome"] == (
        coord_mod._budget_escalation().additional_kwargs["ki_outcome"]
    )
    assert await watchtower._turn_outcome("s1") == "budget_exhausted"
    # What the user reads is the escalation, not a diagnosis.
    assert "without reaching a conclusion" in last.content
    assert "CORTEX_MAX_GATHER_ROUNDS" in last.content
    assert turn.shown == last.content
    assert turn.synthesis.asked == 0
    # The two allowed rounds ran, the third did not, and its call is closed as not run.
    assert turn.tool.ainvoke.await_count == 2
    closer = state["messages"][-2]
    assert (closer.tool_call_id, closer.status) == ("c3", "error")
    assert [s.status for s in state["investigation_plan"]] == ["done"]
    if self_govern:
        from app.cortex.verify import grounding_permits_autofix

        assert not grounding_permits_autofix(state["grounding"])


async def test_a_turn_that_finishes_on_the_last_allowed_round_is_not_marked(mocker):
    turn = _Turn(
        mocker, _call("c1", "get pods"), _call("c2", "get events"),
        AIMessage(content="EVIDENCE_COMPLETE"),
    )

    state = await turn.run(mocker)

    assert state["messages"][-1].content == DIAGNOSIS
    assert "ki_outcome" not in state["messages"][-1].additional_kwargs
    assert await watchtower._turn_outcome("s1") is None


async def test_a_write_the_cap_stopped_is_not_recorded_as_a_change(mocker):
    mocker.patch.object(settings, "KI_POST_CHANGE_SETTLE_SECONDS", 1)
    record = mocker.patch.object(coord_mod, "_maybe_record_direct_outcome")
    turn = _Turn(
        mocker, _call("c1", "get pods"), _call("c2", "get events"),
        _call("c3", "delete pod x -n shop"),
    )

    state = await turn.run(mocker)

    assert coord_mod._ran_mutation(state["messages"]) == (False, [])
    record.assert_not_called()
    # Nor is the escalation stored as an investigation to recall later.
    turn.episode.assert_not_called()
