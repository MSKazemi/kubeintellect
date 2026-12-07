"""A read-only key could cancel a change waiting for approval, and read its command.

Any message posted into a paused session was taken as the answer to its approval, whoever sent it.
A read-only key's "yes", "no" or question cancelled the change (the later approval ran nothing),
and the resumed tool call streamed the command back to that key. Reproduced 2026-12-07 through
`POST /v1/chat/completions`. An automatic investigation's session is `auto-<finding id>`, which a
read-only key can work out from `/v1/findings`.

Only keys that can decide a change may answer one. Everything below is the real route and the real
graphs; only the model, the context steps and kubectl itself are replaced.
"""

from __future__ import annotations

import uuid

import app.agent.workflow as wf
import pytest
from app.core import config
from app.main import app
from fastapi.testclient import TestClient

from tests import test_an_approved_change_runs_once as cortex
from tests.test_two_changes_in_one_reply_are_approved_one_at_a_time import (
    SCALE,
    _Session,
    changes,
    ran,  # noqa: F401  (fixture)
    times,
)

KEYS = {"ki-super": "superadmin", "ki-admin": "admin", "ki-op": "operator", "ki-ro": "readonly"}
SECRET_PART = "--replicas=3"


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for role in ("superadmin", "admin", "operator", "readonly"):
        found = {k for k, v in KEYS.items() if v == role}
        monkeypatch.setattr(type(config.settings), f"{role}_keys", property(lambda s, f=found: f))


def _react_graph(mocker):
    return _Session(mocker, SCALE).graph


def _cortex_graph(mocker):
    mocker.patch.object(cortex.cx, "emit", new=mocker.AsyncMock())
    graph = cortex.graph(mocker, SCALE)
    mocker.patch.object(wf, "get_graph", mocker.AsyncMock(return_value=graph))
    return graph


@pytest.fixture(params=[_react_graph, _cortex_graph], ids=["react", "cortex"])
def paused(request, ran, mocker):  # noqa: F811
    """A session an admin has left waiting for approval, and a way to post into it."""
    graph = request.param(mocker)
    session_id = f"auto-{uuid.uuid4().hex}"
    client = TestClient(app)

    def post(key: str, text: str) -> str:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "X-Session-ID": session_id},
            json={"stream": True, "messages": [{"role": "user", "content": text}]},
        )
        # A read-only key is refused before the request reaches the agent: this session is an admin's.
        assert response.status_code == (403 if key == "ki-ro" else 200)
        return response.text

    async def waiting() -> int:
        state = await graph.aget_state({"configurable": {"thread_id": session_id}})
        return len(wf._pending_approvals(state))

    assert "Approval Required" in post("ki-admin", "scale web")
    return post, waiting


@pytest.mark.parametrize("reply", ["yes", "no", "what is waiting?", "approve all"])
async def test_a_read_only_reply_changes_nothing_and_shows_nothing(paused, ran, reply):  # noqa: F811
    post, waiting = paused

    seen = post("ki-ro", reply)

    assert SECRET_PART not in seen
    assert "read-only" in seen
    assert await waiting() == 1
    assert changes(ran) == []


async def test_the_change_can_still_be_approved_afterwards(paused, ran):  # noqa: F811
    post, waiting = paused
    post("ki-ro", "no")

    post("ki-admin", "yes")

    assert times(ran, SCALE) == 1
    assert await waiting() == 0


@pytest.mark.parametrize("key", ["ki-super", "ki-admin", "ki-op"])
async def test_a_key_that_can_decide_still_answers(paused, ran, key):  # noqa: F811
    post, waiting = paused

    post(key, "yes")

    assert times(ran, SCALE) == 1
    assert await waiting() == 0


async def test_a_role_nobody_has_heard_of_cannot_answer(ran, mocker):  # noqa: F811
    chat = _Session(mocker, SCALE)
    await chat.say("scale web")

    events = [e async for e in wf.stream_events("yes", chat.id, user_role="auditor")]

    assert [e["event"] for e in events] == ["on_approval_not_allowed"]
    assert changes(ran) == []


async def test_a_read_only_key_still_chats_where_nothing_is_waiting(ran, mocker):  # noqa: F811
    chat = _Session(mocker)  # the model asks for no tool and answers "done" after one turn

    events = [e["event"] async for e in wf.stream_events("hello", chat.id, user_role="readonly")]

    assert "on_approval_not_allowed" not in events
    assert "on_chain_end" in events
