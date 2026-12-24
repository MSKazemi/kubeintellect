"""Losing leadership must stop the writes of investigations that are already running.

`stop_sensorium()` cancels the watch streams and the engine, but an autonomous investigation is a task of its own:
it kept going, and a replica that had just stood down could still change the cluster while the new leader's watchtower
worked the same finding. The tasks are not cancelled (a kubectl call runs in a worker thread, which cancelling does
not stop, and killing a plan half way is its own hazard); every write after the stand-down is refused instead.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from app import cluster_id
from app.autonomy import fence
from app.autonomy import watchtower as wt
from app.core.config import settings
from app.detectors import service as sensorium
from app.detectors.models import Finding
from app.tools import kubectl_tool as kt

WRITE = "kubectl create configmap cfg -n a3-1 --from-literal=k=v"
READ = "kubectl get pods -n a3-1"


def _finding(name: str = "web-1") -> Finding:
    return Finding(playbook="CreateContainerConfigError", cluster_id="c", namespace="a3-1",
                   object_name=name, evidence="x")


class Cluster:
    """kubectl faked: records every argv that would have reached the cluster."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[list[str]] = []
        self.outcomes: list[tuple[str, dict]] = []
        monkeypatch.setattr(kt.subprocess, "run", self._run)
        monkeypatch.setattr(kt, "_capture_rollback_point", lambda *a, **k: None)
        monkeypatch.setattr(wt, "_conclude", lambda f, s, o, d: self.outcomes.append((o, d)))

    def _run(self, argv, *a, **k):
        self.calls.append(list(argv))
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    @property
    def writes(self) -> list[list[str]]:
        return [c for c in self.calls if "create" in c]


def _kubectl(session_id: str, command: str, *, unattended: bool = True) -> str:
    conf: dict = {"user_role": "admin", "thread_id": session_id}
    if unattended:
        conf.update(hitl_bypass=True, bound_namespace="a3-1")
    else:
        conf.update(hitl_bypass=False)
    with mock.patch.object(kt, "interrupt", lambda p: True):
        return kt.run_kubectl.invoke({"command": command}, config={"configurable": conf})


@pytest.fixture
def cluster(monkeypatch):
    kt.reset_session_guard()
    # `_stand_down` leaves the sensorium saying "standby"; put its state back for the tests that follow.
    for name in ("_engine", "_absence", "_absence_detail", "_last_db_counts"):
        monkeypatch.setattr(sensorium, name, getattr(sensorium, name))
    monkeypatch.setattr(wt, "_semaphore", None)
    monkeypatch.setattr(wt, "_should_auto_fix", lambda f, level: True)
    monkeypatch.setattr(settings, "AUTO_APPROVE_ENABLED", True)
    monkeypatch.setattr(settings, "SESSION_IDENTITY_ENABLED", False)
    monkeypatch.setattr(settings, "SELF_GOVERN_ENABLED", False)
    monkeypatch.setattr(cluster_id, "resolve_at_startup", lambda: None)

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(wt, "_turn_outcome", nothing)
    monkeypatch.setattr(wt, "_pending_approval", nothing)
    yield Cluster(monkeypatch)
    kt.reset_session_guard()


async def _stand_down() -> None:
    await sensorium.stop_sensorium(sensorium.STANDBY, "another replica holds the singleton lock")


@pytest.mark.asyncio
async def test_a_running_investigation_cannot_write_after_the_stand_down(cluster, monkeypatch):
    replies: list[str] = []

    async def turn(ask, session_id, **kw):
        await _stand_down()
        replies.append(await asyncio.to_thread(_kubectl, session_id, WRITE))
        replies.append(await asyncio.to_thread(_kubectl, session_id, READ))

    monkeypatch.setattr(wt, "_run_turn", turn)
    await wt._investigate(_finding(), "A3")

    assert cluster.writes == [], "a replica that stood down changed the cluster"
    assert replies[0].startswith("[Denied]") and "leader" in replies[0]
    assert replies[1].startswith("ok"), "reading is harmless and stays allowed"
    assert [o for o, _ in cluster.outcomes] == ["error"], "a stand-down says nothing about the fix"


@pytest.mark.asyncio
async def test_a_shutdown_is_not_a_stand_down(cluster, monkeypatch):
    async def turn(ask, session_id, **kw):
        await sensorium.stop_sensorium()
        _kubectl(session_id, WRITE)

    async def fixed(*a, **k):
        return "fixed"

    monkeypatch.setattr(wt, "_run_turn", turn)
    monkeypatch.setattr(wt, "_record_fix_outcome", fixed)
    await wt._investigate(_finding(), "A3")
    assert len(cluster.writes) == 1


@pytest.mark.asyncio
async def test_a_stand_down_between_the_checks_and_the_write_still_refuses_it(cluster, monkeypatch):
    """The dry run and the rollback capture take seconds; leadership can go in that time."""
    monkeypatch.setattr(kt, "_capture_rollback_point", lambda *a, **k: fence.stand_down())

    async def turn(ask, session_id, **kw):
        _kubectl(session_id, WRITE)

    monkeypatch.setattr(wt, "_run_turn", turn)
    await wt._investigate(_finding(), "A3")
    assert cluster.writes == []


@pytest.mark.asyncio
async def test_a_write_refused_after_the_effect_guard_claimed_it_is_recorded(cluster, monkeypatch):
    """An intent with no recorded effect reads as "nobody knows what the cluster did"; here nothing was run."""
    from app.tools import effect_guard

    admission = effect_guard.Admission()
    settled: list[tuple[object, str]] = []

    def settle(adm, output):
        settled.append((adm, output))
        return output

    monkeypatch.setattr(effect_guard, "admit", lambda *a, **k: admission)
    monkeypatch.setattr(effect_guard, "settle", settle)
    monkeypatch.setattr(kt, "_capture_rollback_point", lambda *a, **k: fence.stand_down())

    async def turn(ask, session_id, **kw):
        _kubectl(session_id, WRITE)

    monkeypatch.setattr(wt, "_run_turn", turn)
    await wt._investigate(_finding(), "A3")

    assert cluster.writes == []
    assert settled == [(admission, fence.REFUSAL)]


@pytest.mark.asyncio
async def test_writes_that_ran_before_the_stand_down_are_judged_on_the_workload(cluster, monkeypatch):
    from app.autonomy import verify

    async def turn(ask, session_id, **kw):
        _kubectl(session_id, WRITE)
        await _stand_down()

    async def healthy(target, timeout):
        return "fixed"

    monkeypatch.setattr(wt, "_run_turn", turn)
    monkeypatch.setattr(verify, "verify", healthy)
    await wt._investigate(_finding(), "A3")
    assert len(cluster.writes) == 1
    assert [o for o, _ in cluster.outcomes] == ["fixed"]


@pytest.mark.asyncio
async def test_an_investigation_still_waiting_for_a_slot_never_starts(cluster, monkeypatch):
    gate = asyncio.Event()
    started: list[str] = []

    async def turn(ask, session_id, **kw):
        started.append(session_id)
        await gate.wait()

    monkeypatch.setattr(wt, "_run_turn", turn)
    monkeypatch.setattr(wt, "_semaphore", asyncio.Semaphore(1))
    first = asyncio.create_task(wt._investigate(_finding("a"), "A3"))
    second = asyncio.create_task(wt._investigate(_finding("b"), "A3"))
    for _ in range(100):
        if started:
            break
        await asyncio.sleep(0.01)
    await _stand_down()
    gate.set()
    await asyncio.gather(first, second)
    assert len(started) == 1


@pytest.mark.asyncio
async def test_an_investigation_scheduled_but_not_yet_running_never_starts(cluster, monkeypatch):
    started: list[str] = []

    async def turn(ask, session_id, **kw):
        started.append(session_id)

    monkeypatch.setattr(wt, "_run_turn", turn)
    monkeypatch.setattr(settings, "WATCHTOWER_ENABLED", True)
    monkeypatch.setattr(wt, "level_for_namespace", lambda ns: "A3")
    wt.reset_cooldowns()
    wt.on_finding(_finding())
    await _stand_down()  # before the new task has had a turn on the loop
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert started == []


@pytest.mark.asyncio
async def test_the_apply_turn_of_a_grounded_fix_is_not_started(cluster, monkeypatch):
    turns: list[str] = []

    async def turn(ask, session_id, **kw):
        turns.append(ask)
        await _stand_down()

    async def grounded(session_id):
        return {"checked": True, "unsupported": 0}

    from app.cortex import verify as cortex_verify

    monkeypatch.setattr(wt, "_run_turn", turn)
    monkeypatch.setattr(wt, "_grounding_gates_autofix", lambda: True)
    monkeypatch.setattr(wt, "_turn_grounding", grounded)
    monkeypatch.setattr(cortex_verify, "grounding_permits_autofix", lambda g: True)
    await wt._investigate(_finding(), "A3")
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_human_answering_afterwards_is_not_blocked(cluster, monkeypatch):
    """Their authority does not come from leadership, and the fence lasts only as long as the investigation."""
    sessions: list[str] = []

    async def turn(ask, session_id, **kw):
        sessions.append(session_id)
        await _stand_down()

    monkeypatch.setattr(wt, "_run_turn", turn)
    await wt._investigate(_finding(), "A3")
    _kubectl(sessions[0], WRITE, unattended=False)
    assert len(cluster.writes) == 1
