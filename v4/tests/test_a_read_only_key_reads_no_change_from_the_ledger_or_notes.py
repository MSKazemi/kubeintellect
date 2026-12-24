"""Two more places a change was named to a read-only key, and server record ids it could write under.

* With self-governance on, each effect ledger row is mirrored into the decision log with the command, the parsed
  intent and, on a fork, the earlier command. Only a field called `command` that matched the approval request was
  withheld.
* A rollback point's capture notes name the objects being changed.
* A chat request could use the id the detectors' firings are recorded under.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest
from app.agent import workflow
from app.api.v1 import change_details
from app.api.v1.endpoints import chat_completions as chat
from app.api.v1.endpoints import episodes
from app.core import config
from app.db import effect_log, flight_recorder
from app.main import app
from app.streaming import emitter
from app.tools import effect_guard
from fastapi.testclient import TestClient

KEYS = {"ki-super": "superadmin", "ki-admin": "admin", "ki-op": "operator", "ki-ro": "readonly"}
MARK = "zq-only-in-the-change"
COMMAND = f"kubectl delete pvc {MARK} -n shop"
NOTE = f"pvc {MARK}: redacted"


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(config.settings, "RATE_LIMIT_ENABLED", False)
    for role in ("superadmin", "admin", "operator", "readonly"):
        found = {k for k, v in KEYS.items() if v == role}
        monkeypatch.setattr(type(config.settings), f"{role}_keys", property(lambda s, f=found: f))


def _ledger_frames(monkeypatch) -> list[dict]:
    """The frames replay builds from what the ledger itself mirrors."""
    written: list[dict] = []
    monkeypatch.setattr(flight_recorder, "record", lambda _sid, kind, payload: written.append({**payload, "type": kind}))
    binding = effect_guard.Binding(
        session_id="s1",
        rollback_point="turn:m1",
        branch_id="main",
        action="delete:pvc",
        canonical_key="k1",
        intent=effect_guard.canonical_intent(COMMAND.split(), None),
        command=COMMAND,
    )
    rows = [
        (effect_log.APPROVAL_ISSUED, {"token": "apv-1", "purpose": "approve"}),
        (effect_log.FORK, {"token": "apv-1", "new_branch_id": "br-1", "prior": f"`{COMMAND}` (effect-log seq 0)"}),
    ]
    for seq, (kind, extra) in enumerate(rows):
        effect_log._mirror("s1", {"kind": kind, "seq": seq, "hash": f"h{seq}", "payload": {**binding.fields(), **extra}})
    assert len(written) == 2 and MARK in json.dumps(written)  # the record does hold it
    return written


@pytest.mark.parametrize("role", ["readonly", "auditor"])
def test_a_ledger_row_does_not_name_the_change(monkeypatch, role):
    shown = change_details.for_role(_ledger_frames(monkeypatch), role)

    assert MARK not in json.dumps(shown)
    assert [f["command"] for f in shown] == [change_details.WITHHELD] * 2
    assert [f["effect_kind"] for f in shown] == [effect_log.APPROVAL_ISSUED, effect_log.FORK]
    assert [f["type"] for f in shown] == [effect_log.MIRROR_KIND] * 2
    assert not any({"intent", "prior", "token", "action", "canonical_key"} & f.keys() for f in shown)


@pytest.mark.parametrize("role", ["superadmin", "admin", "operator"])
def test_a_key_that_can_decide_reads_the_whole_ledger_row(monkeypatch, role):
    frames = _ledger_frames(monkeypatch)

    assert change_details.for_role(frames, role) == frames


@pytest.mark.parametrize("key, sees", [("ki-ro", False), ("ki-op", True)])
def test_the_episode_replay_applies_it(monkeypatch, key, sees):
    frames = _ledger_frames(monkeypatch)

    async def fetch(_id):
        return [{"seq": i, "kind": f["type"], "payload": json.dumps(f), "created_at": 0} for i, f in enumerate(frames, 1)]

    async def verify(_id, _rows):
        return SimpleNamespace(valid=True, verified=True)

    monkeypatch.setattr(episodes, "fetch_episode", fetch)
    monkeypatch.setattr(episodes, "verify_episode", verify)
    response = TestClient(app).get("/v1/episodes/s1/replay", headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == 200
    assert (MARK in response.text) is sees


def test_capture_notes_do_not_name_the_objects_in_a_replay():
    frame = {"type": "rollback_point", "rollback_id": "rb1", "command": COMMAND, "capture_notes": [NOTE]}

    [shown] = change_details.for_role([frame], "readonly")
    [full] = change_details.for_role([frame], "operator")

    assert MARK not in json.dumps(shown)
    assert shown["capture_notes"] == [change_details.WITHHELD]
    assert full == frame


def test_capture_notes_do_not_name_the_objects_in_the_digest():
    built = {"rollback_points": [
        {"rollback_id": "rb1", "command": COMMAND, "restorable": False, "capture_notes": [NOTE]},
        {"rollback_id": "rb2", "command": COMMAND, "restorable": True, "capture_notes": []},
    ]}

    first, second = change_details.digest_for_role(built, "readonly")["rollback_points"]

    assert MARK not in json.dumps([first, second])
    assert first["capture_notes"] == [change_details.WITHHELD] and first["restorable"] is False
    assert second["capture_notes"] == []
    assert change_details.digest_for_role(built, "operator") == built
    assert built["rollback_points"][0]["capture_notes"] == [NOTE]


def _post(monkeypatch, key: str, session_id: str):
    """The real route, with an empty store and a turn that only closes its stream."""
    graph = SimpleNamespace(aget_state=mock.AsyncMock(return_value=SimpleNamespace(values={})))
    monkeypatch.setattr(workflow, "get_graph", mock.AsyncMock(return_value=graph))

    async def run(_message, sid, *_args, **_kwargs):
        await emitter.close_session(sid)

    ran = mock.AsyncMock(side_effect=run)
    monkeypatch.setattr(chat, "run_session", ran)
    response = TestClient(app).post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "X-Session-ID": session_id},
        json={"stream": True, "messages": [{"role": "user", "content": "hello"}]},
    )
    return response, ran


@pytest.mark.parametrize("session_id", ["findings:default", "shadow-findings:default", "findings:", "auto-f1"])
def test_a_read_only_key_cannot_write_under_a_server_record_id(monkeypatch, session_id):
    response, ran = _post(monkeypatch, "ki-ro", session_id)

    assert response.status_code == 403
    ran.assert_not_called()
    assert not emitter.has_history(session_id)


def test_a_read_only_key_still_starts_a_session_of_its_own(monkeypatch):
    response, ran = _post(monkeypatch, "ki-ro", "my-findings-review")

    assert response.status_code == 200
    ran.assert_called_once()
