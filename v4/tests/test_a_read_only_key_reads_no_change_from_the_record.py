"""A read-only key could still read a change from the flight record after 2.9.2.

Three ways, found 2026-12-07:

* `GET /v1/episodes/{id}/postmortem` had no role filter, and put each approval request and rollback
  point, command included, into `timeline` and `tried`.
* The command stored on a rollback point is rebuilt from the split arguments, so a quoted one
  (`-p '{...}'`) no longer matched the request word for word and replay sent it in full.
* The manifests captured before a change (`pre_state`) were never withheld.
"""

from __future__ import annotations

import json
import shlex
from types import SimpleNamespace

import pytest
from app.api.v1 import change_details
from app.api.v1.endpoints import episodes
from app.core import config
from app.db import flight_recorder
from app.main import app
from fastapi.testclient import TestClient

ASKED = """kubectl patch deployment web -n shop -p '{"spec": {"replicas": 99}}'"""
RECORDED = " ".join(shlex.split(ASKED))  # what a rollback point stores
STATE = "kind: Deployment\nmetadata:\n  name: web\nspec:\n  replicas: 2\n"
FRAMES = [
    {"type": "tool_call", "tool": "run_kubectl", "command": "kubectl get pods -n shop"},
    {"type": "tool_call", "tool": "run_kubectl", "command": ASKED},
    {"type": "hitl_request", "action_id": "a1", "risk_level": "high", "command": ASKED},
    {"type": "rollback_point", "rollback_id": "rb1", "command": RECORDED, "pre_state": [STATE], "restorable": True},
]
KEYS = {"ki-super": "superadmin", "ki-admin": "admin", "ki-op": "operator", "ki-ro": "readonly"}
CHANGE_MARKS = ("patch deployment", "99", "replicas: 2")


@pytest.fixture(autouse=True)
def record(monkeypatch):
    for role in ("superadmin", "admin", "operator", "readonly"):
        found = {k for k, v in KEYS.items() if v == role}
        monkeypatch.setattr(type(config.settings), f"{role}_keys", property(lambda s, f=found: f))

    async def fetch(_id):
        return [{"seq": i, "kind": f["type"], "payload": json.dumps(f), "created_at": 0} for i, f in enumerate(FRAMES, 1)]

    async def verify(_id, _rows):
        return SimpleNamespace(valid=True, verified=True)

    for target in (flight_recorder, episodes):
        monkeypatch.setattr(target, "fetch_episode", fetch)
        monkeypatch.setattr(target, "verify_episode", verify)


def _get(path: str, key: str):
    response = TestClient(app).get(path, headers={"Authorization": f"Bearer {key}"})
    assert response.status_code == 200
    return response


ROUTES = [
    "/v1/episodes/e1/replay",
    "/v1/episodes/e1/postmortem?narrative=false",
    "/v1/episodes/e1/postmortem?format=markdown&narrative=false",
]


@pytest.mark.parametrize("path", ROUTES)
def test_a_read_only_key_reads_nothing_of_the_change(path):
    text = _get(path, "ki-ro").text

    assert [mark for mark in CHANGE_MARKS if mark in text] == []


@pytest.mark.parametrize("path", ROUTES[:2])
def test_a_read_only_key_still_reads_what_was_only_looked_at(path):
    assert "kubectl get pods -n shop" in _get(path, "ki-ro").text


def test_the_postmortem_still_says_an_approval_was_asked_for():
    tried = _get(ROUTES[1], "ki-ro").json()["tried"]

    assert len(tried) == 2 and all(change_details.WITHHELD in line for line in tried)


@pytest.mark.parametrize("key", ["ki-super", "ki-admin", "ki-op"])
@pytest.mark.parametrize("path", ROUTES[:2])
def test_a_key_that_can_decide_still_reads_the_change(path, key):
    assert "patch deployment" in _get(path, key).text


def test_a_rollback_point_is_a_change_even_with_no_request_on_record():
    """An auto-approved write leaves a rollback point and no request. The digest already withholds those."""
    [frame] = change_details.for_role([FRAMES[3]], "readonly")

    assert frame["command"] == change_details.WITHHELD
    assert frame["pre_state"] == [change_details.WITHHELD]
    assert frame["rollback_id"] == "rb1" and frame["restorable"] is True


def test_the_stored_frames_are_not_changed_for_the_next_reader():
    original = json.dumps(FRAMES)
    change_details.for_role(FRAMES, "readonly")

    assert json.dumps(FRAMES) == original
