"""A past answer can be shown again, without becoming a new way to leak or mislead.

The flight recorder skips streamed tokens, so a replay cannot show what was answered. The stored
conversation can. The three ways that could go wrong: passing an earlier turn's answer off as the
latest one, handing out the command of a change still waiting for approval, and reporting a store
that could not be read as a session with no answer.
"""

from types import SimpleNamespace

from app.agent.session_answer import read_stored_answer
from app.api.v1.endpoints import sessions
from app.core import config
from app.main import app
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

CALL = {"name": "run_kubectl", "args": {"command": "kubectl get pods"}, "id": "c1"}
TURN = [
    HumanMessage("why does checkout restart?"),
    AIMessage("", tool_calls=[CALL]),
    ToolMessage("checkout 0/1", tool_call_id="c1"),
    AIMessage("The memory limit is too low."),
]


def test_the_last_turns_answer_is_returned():
    got = read_stored_answer(TURN, awaiting_approval=False)
    assert (got.status, got.answer) == ("answered", "The memory limit is too low.")
    assert (
        got.question == "why does checkout restart?" and got.redaction_changed is False
    )


def test_an_earlier_turns_answer_is_never_passed_off_as_this_one():
    got = read_stored_answer(
        [*TURN, HumanMessage("and search?")], awaiting_approval=False
    )
    assert (got.status, got.answer) == ("no_answer", None)


def test_a_paused_session_returns_neither_answer_nor_command():
    messages = [
        HumanMessage("fix it"),
        AIMessage("I will apply it.", tool_calls=[CALL]),
    ]
    got = read_stored_answer(messages, awaiting_approval=True)
    assert (got.status, got.answer) == ("awaiting_approval", None)


def test_a_turn_that_has_not_finished_has_no_answer_yet():
    # On the Cortex graph the gather loop ends on a text reply before the answer is written.
    messages = [*TURN[:3], AIMessage("I have what I need; let me now summarise.")]
    got = read_stored_answer(messages, awaiting_approval=False, unfinished=True)
    assert (got.status, got.answer) == ("unfinished", None)


def test_secrets_are_redacted_and_the_change_is_reported():
    messages = [HumanMessage("q"), AIMessage("password: sample-not-a-real-password")]
    got = read_stored_answer(messages, awaiting_approval=False)
    assert (
        "sample-not-a-real-password" not in got.answer and got.redaction_changed is True
    )


def test_a_long_answer_is_not_cut():
    long = "word " * 2000
    got = read_stored_answer(
        [HumanMessage("q"), AIMessage(long)], awaiting_approval=False
    )
    assert len(got.answer) >= len(long.strip())


def test_a_conversation_with_no_question_in_it_has_no_answer():
    got = read_stored_answer([], awaiting_approval=False)
    assert (got.status, got.question, got.answer) == ("no_answer", None, None)


def _graph(snapshot=None, error=None):
    class G:
        async def aget_state(self, _config):
            if error:
                raise error
            return snapshot

    async def get_graph():
        return G()

    return get_graph


def _get(monkeypatch, fake, key=None):
    monkeypatch.setattr(sessions, "get_graph", fake)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return TestClient(app, raise_server_exceptions=False).get(
        "/v1/sessions/s1/answer", headers=headers
    )


def test_the_route_answers(monkeypatch):
    r = _get(monkeypatch, _graph(SimpleNamespace(values={"messages": TURN}, tasks=())))
    assert (
        r.status_code == 200
        and r.json()["status"] == "answered"
        and r.json()["session_id"] == "s1"
    )


def test_the_route_sees_a_turn_that_still_has_work_to_do(monkeypatch):
    # Running, or failed part way: the stored conversation cannot tell which.
    snapshot = SimpleNamespace(
        values={"messages": TURN}, tasks=(), next=("synthesize",)
    )
    r = _get(monkeypatch, _graph(snapshot))
    assert (r.json()["status"], r.json()["answer"]) == ("unfinished", None)


def test_the_route_sees_a_waiting_approval(monkeypatch):
    waiting = SimpleNamespace(
        interrupts=(
            SimpleNamespace(value={"type": "hitl", "command": "kubectl delete x"}),
        )
    )
    r = _get(
        monkeypatch,
        _graph(SimpleNamespace(values={"messages": TURN[:2]}, tasks=(waiting,))),
    )
    assert r.json()["status"] == "awaiting_approval" and "delete" not in r.text


def test_an_unknown_session_is_404(monkeypatch):
    r = _get(monkeypatch, _graph(SimpleNamespace(values={}, tasks=())))
    assert r.status_code == 404 and "no stored conversation" in r.json()["detail"]


def test_an_unreadable_store_is_503_and_leaks_nothing(monkeypatch):
    r = _get(monkeypatch, _graph(error=OSError("postgresql://u:hunter2@db/x")))
    assert r.status_code == 503 and "hunter2" not in r.text
    assert "not the same as" in r.json()["detail"]


def test_a_dashboard_key_may_not_read_answers(monkeypatch):
    monkeypatch.setattr(
        type(config.settings), "dashboard_keys", property(lambda s: {"ki-test-dash"})
    )
    monkeypatch.setattr(
        type(config.settings), "admin_keys", property(lambda s: {"ki-test-admin"})
    )
    r = _get(
        monkeypatch,
        _graph(SimpleNamespace(values={"messages": TURN}, tasks=())),
        "ki-test-dash",
    )
    assert r.status_code == 403
