"""A command that was refused, denied or failed changed nothing, so it must not be learned as a fix.

`_ran_mutation` looked only at what the model asked for. A turn whose `kubectl scale` was refused by
the role check, or answered "no" at the approval gate, was verified against the cluster and could be
saved as a "Direct fix", seed a failure pattern and be shown to later users as one that worked.
"""
from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.nodes import coordinator
from app.agent.refusal import BLOCKED, CANCELLED, REFUSED

COMMAND = "kubectl scale deployment web -n shop --replicas=3"


def _turn(result: str | None, command: str = COMMAND, call_id: str = "c1") -> list:
    messages: list = [
        HumanMessage(content="fix it"),
        AIMessage(content="", tool_calls=[{"name": "run_kubectl", "args": {"command": command}, "id": call_id}]),
    ]
    if result is not None:
        messages.append(ToolMessage(content=result, tool_call_id=call_id))
    return messages


@pytest.mark.parametrize("result", [
    CANCELLED,
    REFUSED,
    BLOCKED,
    "[Permission Denied] Your API key has read-only access. ",
    "[Protected] That namespace is not writable.",
    "[Denied] Autonomous write blocked (budget): `kubectl scale`.",
    "[No change] The server reports no difference.",
    "[Stopped] This session repeated the same step(s).",
    "[kubectl exited 1] Error from server (NotFound): deployments.apps \"web\" not found",
])
def test_a_command_that_did_not_run_is_not_a_change(result):
    assert coordinator._ran_mutation(_turn(result)) == (False, [])
    assert coordinator._extract_mutation_pairs(_turn(result)) == []


def test_a_command_that_ran_still_counts():
    messages = _turn("deployment.apps/web scaled")

    assert coordinator._ran_mutation(messages) == (True, [COMMAND])
    assert [p["command"] for p in coordinator._extract_mutation_pairs(messages)] == [COMMAND]


def test_only_the_command_that_ran_is_kept():
    refused = "kubectl delete deployment web -n shop"
    messages = _turn("[Permission Denied] no", refused, "a") + _turn("deployment.apps/web scaled", COMMAND, "b")

    assert coordinator._ran_mutation(messages) == (True, [COMMAND])
