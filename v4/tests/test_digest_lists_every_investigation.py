"""An investigation that recorded no conclusion still happened.

The digest took investigations from the episodes table only. An episode is written when a turn ends
in a root-cause analysis or in a change, so a watchtower turn that read the cluster and simply
answered left the digest saying "0 autonomous investigation(s)". The flight recorder had the turn.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from app.detectors import service as detector_service
from app.digest import builder
from app.sensorium import k8s_watcher
from app.sensorium.k8s_watcher import StreamHealth, reset_stream_health


class _Engine:
    detectors = tuple(range(20))
    trend_blind_since = None
    last_trend_error = None


@pytest.fixture(autouse=True)
def _something_is_watching(monkeypatch):
    """Without a connected stream the digest says it is incomplete, which is not under test here."""
    reset_stream_health()
    monkeypatch.setattr(detector_service, "_engine", _Engine())
    health = StreamHealth("get pods -A")
    health.connected = True
    k8s_watcher._streams["get pods -A"] = health
    yield
    reset_stream_health()


class _Pool:
    def __init__(self, decisions, episodes=()):
        self.decisions, self.episodes = list(decisions), list(episodes)

    async def fetch(self, sql, *_args):
        return self.decisions if "decision_log" in sql else self.episodes


def _row(session: str, kind: str, **payload):
    return {"episode_id": session, "kind": kind, "payload": json.dumps(payload),
            "created_at": datetime.now(tz=UTC)}


def _finding():
    return _row("findings:c1", "finding", id="fnd-1", playbook="CrashLoopBackOff",
                namespace="shop", object="web-1")


def _turn(session: str = "auto-fnd-1"):
    return [_row(session, "status"), _row(session, "tool_call", command="kubectl get pods -n shop"),
            _row(session, "final")]


async def _digest(mocker, pool):
    mocker.patch.object(builder, "_get_pool", return_value=pool)
    return await builder.build_digest(hours=24)


@pytest.mark.asyncio
async def test_a_turn_without_an_episode_is_listed_once(mocker):
    digest = await _digest(mocker, _Pool([_finding(), *_turn()]))
    [investigation] = digest["auto_investigations"]
    assert investigation["namespace"] == "shop"
    assert investigation["playbooks"] == ["CrashLoopBackOff"]
    assert investigation["outcome"] == "no_conclusion"
    assert investigation["verified"] is None
    assert "web-1" in investigation["summary"] and "auto-fnd-1" in investigation["summary"]
    assert "1 autonomous investigation(s)" in digest["summary"]


@pytest.mark.asyncio
async def test_a_turn_with_an_episode_is_not_listed_twice(mocker):
    episode = {"request_id": "auto-fnd-1", "trigger_kind": "detector",
               "trigger_detail": "[autonomous investigation — triggered by detector CrashLoopBackOff]",
               "summary": "bad command", "outcome": "report_only", "verified": None,
               "namespace": "shop", "playbooks": ["CrashLoopBackOff"],
               "started_at": datetime.now(tz=UTC)}
    digest = await _digest(mocker, _Pool([_finding(), *_turn()], [episode]))
    assert [a["outcome"] for a in digest["auto_investigations"]] == ["report_only"]


@pytest.mark.asyncio
async def test_a_turn_whose_finding_is_outside_the_window_is_still_listed(mocker):
    digest = await _digest(mocker, _Pool(_turn()))
    [investigation] = digest["auto_investigations"]
    assert investigation["namespace"] == ""
    assert investigation["playbooks"] == []
    assert "auto-fnd-1" in investigation["summary"]


@pytest.mark.asyncio
async def test_a_person_s_session_is_not_an_investigation(mocker):
    digest = await _digest(mocker, _Pool(_turn("sess-1")))
    assert digest["auto_investigations"] == []
    assert digest["user_sessions"] == 1


# ── A row can be opened: each investigation names its session ────────────────


@pytest.mark.asyncio
async def test_a_turn_without_an_episode_carries_its_session_id(mocker):
    digest = await _digest(mocker, _Pool([_finding(), *_turn()]))
    assert digest["auto_investigations"][0]["session_id"] == "auto-fnd-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("request_id", ["auto-fnd-2", None])
async def test_an_episode_carries_its_request_id(mocker, request_id):
    episode = {"trigger_kind": "detector", "trigger_detail": "autonomous investigation", "summary": "s",
               "outcome": "report_only", "verified": None, "namespace": "shop", "playbooks": [],
               "started_at": datetime.now(tz=UTC), "request_id": request_id}
    digest = await _digest(mocker, _Pool([], [episode]))
    assert digest["auto_investigations"][0]["session_id"] == request_id
