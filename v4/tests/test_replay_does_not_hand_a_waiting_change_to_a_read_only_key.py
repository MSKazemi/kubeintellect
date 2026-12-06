"""A read-only key could read the command and YAML of a change that was still waiting for approval.

Both replay routes stream stored frames as they were recorded. The approval request is one of
those frames, so any valid key, read-only included, could read exactly what an operator was being
asked to approve (the command, and for `apply` the whole manifest), plus the tool call that
raised it. Only keys that can decide a change may read what the change is; everyone else still
sees that an approval was asked for, and at what risk.
"""

import json
from types import SimpleNamespace

import pytest
from app.api.v1 import change_details
from app.api.v1.endpoints import episodes, events
from app.core import config
from app.main import app
from fastapi.testclient import TestClient

CHANGE = "kubectl apply -f - -n shop"
YAML = "kind: Deployment\nmetadata:\n  name: checkout\nspec:\n  replicas: 99\n"
FRAMES = [
    {"type": "tool_call", "tool": "run_kubectl", "command": "kubectl get pods -n shop"},
    {"type": "tool_result", "tool": "run_kubectl", "output": "checkout-7d9 0/1"},
    {"type": "tool_call", "tool": "run_kubectl", "command": CHANGE},
    {
        "type": "hitl_request",
        "action_id": "a1",
        "risk_level": "high",
        "command": CHANGE,
        "stdin_yaml": YAML,
        "cluster": "prod-eu",
    },
    {"type": "rollback_point", "command": CHANGE, "restorable": True},
]
KEYS = {
    "ki-super": "superadmin",
    "ki-admin": "admin",
    "ki-op": "operator",
    "ki-ro": "readonly",
}


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for role in ("superadmin", "admin", "operator", "readonly"):
        found = {k for k, v in KEYS.items() if v == role}
        monkeypatch.setattr(
            type(config.settings), f"{role}_keys", property(lambda s, f=found: f)
        )


def _events_replay(monkeypatch, key):
    monkeypatch.setattr(events, "has_history", lambda _sid: True)
    monkeypatch.setattr(events, "get_history", lambda _sid: [dict(f) for f in FRAMES])
    return TestClient(app).get(
        "/v1/events/replay/s1", headers={"Authorization": f"Bearer {key}"}
    )


def _episode_replay(monkeypatch, key):
    async def fetch(_id):
        return [{"kind": f["type"], "payload": json.dumps(f)} for f in FRAMES]

    async def verify(_id, _rows):
        return SimpleNamespace(valid=True, verified=True)

    monkeypatch.setattr(episodes, "fetch_episode", fetch)
    monkeypatch.setattr(episodes, "verify_episode", verify)
    return TestClient(app).get(
        "/v1/episodes/e1/replay", headers={"Authorization": f"Bearer {key}"}
    )


def _frames(response):
    lines = [
        x[len("data: ") :] for x in response.text.splitlines() if x.startswith("data: ")
    ]
    return [json.loads(x) for x in lines if x != "[DONE]"]


ROUTES = [_events_replay, _episode_replay]


@pytest.mark.parametrize("route", ROUTES)
def test_a_read_only_key_never_receives_the_change_or_its_yaml(monkeypatch, route):
    r = route(monkeypatch, "ki-ro")
    assert r.status_code == 200
    assert (
        "replicas" not in r.text
        and "apply -f" not in r.text
        and "Deployment" not in r.text
    )


@pytest.mark.parametrize("route", ROUTES)
def test_a_read_only_key_still_sees_that_an_approval_was_asked_for(monkeypatch, route):
    asked = [
        f for f in _frames(route(monkeypatch, "ki-ro")) if f["type"] == "hitl_request"
    ]
    assert len(asked) == 1
    assert asked[0]["risk_level"] == "high" and asked[0]["action_id"] == "a1"
    assert asked[0]["command"] == change_details.WITHHELD
    assert asked[0]["stdin_yaml"] == change_details.WITHHELD


@pytest.mark.parametrize("route", ROUTES)
def test_a_read_only_key_still_reads_everything_that_was_not_a_change(
    monkeypatch, route
):
    got = _frames(route(monkeypatch, "ki-ro"))
    assert any(f.get("command") == "kubectl get pods -n shop" for f in got)
    assert any(f.get("output") == "checkout-7d9 0/1" for f in got)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("key", ["ki-op", "ki-admin", "ki-super"])
def test_keys_that_can_decide_still_read_the_whole_change(monkeypatch, route, key):
    asked = [f for f in _frames(route(monkeypatch, key)) if f["type"] == "hitl_request"]
    assert asked[0]["command"] == CHANGE and asked[0]["stdin_yaml"] == YAML


def test_a_role_nobody_has_heard_of_is_treated_as_read_only():
    out = change_details.for_role(FRAMES, "auditor")
    assert YAML not in json.dumps(out) and CHANGE not in json.dumps(out)


def test_the_stored_frames_are_not_changed_for_the_next_reader():
    original = json.dumps(FRAMES)
    change_details.for_role(FRAMES, "readonly")
    assert json.dumps(FRAMES) == original


def test_a_call_that_only_looks_like_the_change_is_still_shown_when_nothing_asked():
    frames = [{"type": "tool_call", "tool": "run_kubectl", "command": CHANGE}]
    assert change_details.for_role(frames, "readonly") == frames


# The morning digest lists the state captured before each change, with the command.
def _digest(monkeypatch, key, fmt="json"):
    from app.api.v1.endpoints import digest as digest_api

    async def fake(hours=24.0):
        return {
            "rollback_points": [
                {
                    "rollback_id": "rb1",
                    "command": CHANGE,
                    "restorable": True,
                    "capture_notes": [],
                }
            ],
            "findings": [],
        }

    monkeypatch.setattr(digest_api, "build_digest", fake)
    monkeypatch.setattr(
        digest_api,
        "render_markdown",
        lambda d: "\n".join(r["command"] for r in d["rollback_points"]),
    )
    return TestClient(app).get(
        f"/v1/digest?format={fmt}", headers={"Authorization": f"Bearer {key}"}
    )


@pytest.mark.parametrize("fmt", ["json", "markdown"])
def test_the_digest_does_not_hand_a_read_only_key_the_command_of_a_change(
    monkeypatch, fmt
):
    r = _digest(monkeypatch, "ki-ro", fmt)
    assert r.status_code == 200 and "apply -f" not in r.text
    if fmt == "json":
        point = r.json()["rollback_points"][0]
        assert point["command"] == change_details.WITHHELD
        assert point["rollback_id"] == "rb1" and point["restorable"] is True


@pytest.mark.parametrize("key", ["ki-op", "ki-admin", "ki-super"])
def test_the_digest_still_gives_a_deciding_key_the_command(monkeypatch, key):
    assert _digest(monkeypatch, key).json()["rollback_points"][0]["command"] == CHANGE


def test_filtering_the_digest_does_not_change_the_one_that_was_built():
    built = {"rollback_points": [{"command": CHANGE}]}
    change_details.digest_for_role(built, "readonly")
    assert built["rollback_points"][0]["command"] == CHANGE
