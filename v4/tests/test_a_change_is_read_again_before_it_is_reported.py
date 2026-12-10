"""A pod that has just started proves nothing.

After an approved change the Cortex graph answered at once, and reported a worker as fixed that was
OOMKilled again seconds later. The server now waits, reads the pods itself and gives that to the
model writing the answer.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage

from app.agent import refusal
from app.core.config import settings
from app.cortex import graph

PODS = "NAME  READY  STATUS     RESTARTS\nw-1   0/1    OOMKilled  3"


class _Llm:
    seen: list = []

    async def astream(self, messages, config):
        self.seen = messages
        yield AIMessageChunk(content="answer")


def _turn(command: str, result: str) -> list:
    return [
        HumanMessage(content="fix it"),
        AIMessage(content="", tool_calls=[{"name": "run_kubectl", "args": {"command": command}, "id": "1"}]),
        ToolMessage(content=result, tool_call_id="1", name="run_kubectl"),
        AIMessage(content="EVIDENCE_COMPLETE"),
    ]


def _synthesize(messages: list, settle: int = 30):
    llm, sleep, tool = _Llm(), AsyncMock(), AsyncMock()
    tool.ainvoke.return_value = PODS
    state = {"session_id": "s", "user_role": "admin", "messages": messages, "turn_start_index": 0}
    with patch("app.cortex.models.get_synthesis_llm", lambda: llm), \
         patch.object(graph, "emit", AsyncMock()), \
         patch.object(graph.asyncio, "sleep", sleep), \
         patch.object(graph, "run_kubectl", tool), \
         patch.object(settings, "KI_POST_CHANGE_SETTLE_SECONDS", settle):
        result = asyncio.run(graph.synthesize(state, {"configurable": {}}))
    return llm, sleep, tool, result


def test_the_pods_are_read_after_the_wait_and_shown_to_the_model():
    llm, sleep, tool, result = _synthesize(
        _turn("kubectl set resources deploy w -n shop --limits=memory=1Gi", "updated"))

    sleep.assert_awaited_once_with(30)
    assert tool.ainvoke.await_args.args[0] == {"command": "kubectl get pods -n shop"}
    assert PODS in llm.seen[-1].content
    assert all(PODS not in str(m.content) for m in result["messages"])  # not stored


def test_nothing_changed_means_no_wait():
    for command, output in (
        ("kubectl get pods -n shop", PODS),
        ("kubectl delete pod w -n shop", refusal.CANCELLED),
        ("kubectl delete pod w -n shop", "[blocked] not allowed"),
    ):
        _, sleep, tool, _ = _synthesize(_turn(command, output))
        sleep.assert_not_awaited()
        tool.ainvoke.assert_not_awaited()


def test_zero_turns_it_off():
    _, sleep, _, _ = _synthesize(_turn("kubectl delete pod w -n shop", "deleted"), settle=0)

    sleep.assert_not_awaited()


def test_every_changed_namespace_is_read():
    messages = _turn("kubectl delete pod w --namespace=shop", "deleted")
    messages[3:3] = [AIMessage(content="", tool_calls=[{"name": "run_kubectl", "args": {"command": "kubectl rollout restart deploy/a"}, "id": "2"}]), ToolMessage(content="restarted", tool_call_id="2", name="run_kubectl")]

    _, _, tool, _ = _synthesize(messages)

    assert [c.args[0]["command"] for c in tool.ainvoke.await_args_list] == [
        "kubectl get pods -n shop", "kubectl get pods"]


def test_the_namespace_of_an_applied_manifest_is_read():
    messages = _turn("kubectl apply -f -", "configured")
    messages[1].tool_calls[0]["args"]["stdin"] = "kind: Deployment\nmetadata:\n  name: w\n  namespace: shop\n"

    _, _, tool, _ = _synthesize(messages)

    assert [c.args[0]["command"] for c in tool.ainvoke.await_args_list] == ["kubectl get pods -n shop"]
