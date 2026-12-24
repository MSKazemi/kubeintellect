"""A status delivered by a watch that has since dropped is not the current status."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.detectors import engine as engine_module
from app.detectors.engine import DetectorEngine
from app.detectors.models import parse_detect_block
from app.sensorium import k8s_watcher as W
from app.sensorium.observations import CLUSTER_SCOPE, WATCH_GAP, Observation

T0 = 1_000_000.0

UNHEALTHY = {"kind": "Event", "reason_regex": "^Unhealthy$", "involved_kind": "Pod"}
RUNNING_BUT_UNHEALTHY = {
    "all_of": [{"kind": "Pod", "status_regex": "^Running$"}, UNHEALTHY], "window_seconds": 300,
}
UNHEALTHY_NOT_CRASHLOOPING = {
    "all_of": [UNHEALTHY],
    "none_of": [{"kind": "Pod", "status_regex": "^CrashLoopBackOff$"}], "window_seconds": 300,
}
CRASHLOOPING = {
    "watch_predicates": [{"kind": "Pod", "status_regex": "^CrashLoopBackOff$"}],
    "debounce_seconds": 60,
}


def status(value, ts=T0, name="web-1", ns="default"):
    return Observation(kind="pod_status", cluster_id="t", namespace=ns, name=name,
                       fields={"status": value, "watch_type": "ADDED"}, ts=ts)


def unhealthy(ts=T0, name="web-1", ns="default"):
    return Observation(kind="event", cluster_id="t", namespace=ns, name=name,
                       fields={"reason": "Unhealthy", "message": "m", "involved_kind": "Pod"},
                       ts=ts)


def gap(ts=T0, resource_kind="pod_status", ns=""):
    return Observation(kind=WATCH_GAP, cluster_id="t", namespace=ns, name="",
                       fields={"resource_kind": resource_kind}, ts=ts)


def engine(raw, shadow=False) -> DetectorEngine:
    block = parse_detect_block("D", raw)
    assert block is not None
    if shadow:
        return DetectorEngine(detectors=(), shadow_detectors=(block,), cluster_id="t")
    return DetectorEngine(detectors=(block,), cluster_id="t")


class TestComposites:
    @pytest.mark.parametrize("raw,value", [
        (RUNNING_BUT_UNHEALTHY, "Running"), (UNHEALTHY_NOT_CRASHLOOPING, "Running"),
    ])
    @pytest.mark.parametrize("shadow", [False, True])
    def test_a_status_from_before_the_gap_satisfies_nothing(self, raw, value, shadow):
        eng = engine(raw, shadow)
        eng.process(status(value))
        eng.process(gap(T0 + 1))
        assert eng.process(unhealthy(T0 + 2)) == []
        assert list(eng.shadow_findings) == []

    @pytest.mark.parametrize("raw", [RUNNING_BUT_UNHEALTHY, UNHEALTHY_NOT_CRASHLOOPING])
    def test_the_status_delivered_again_counts(self, raw):
        eng = engine(raw)
        eng.process(status("Running"))
        eng.process(gap(T0 + 1))
        eng.process(unhealthy(T0 + 2))
        assert len(eng.process(status("Running", ts=T0 + 3))) == 1

    def test_another_scope_or_kind_going_down_changes_nothing(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        eng.process(gap(T0 + 1, ns="other"))
        eng.process(gap(T0 + 1, resource_kind="node_status"))
        assert len(eng.process(unhealthy(T0 + 2))) == 1

    def test_a_reconnect_does_not_refire_a_fired_composite(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        assert len(eng.process(unhealthy(T0 + 1))) == 1
        eng.process(gap(T0 + 2))
        eng.tick(T0 + 3)
        assert eng.process(status("Running", ts=T0 + 4)) == []


class TestArmedStatusKeys:
    def test_it_does_not_fire_while_the_watch_is_down(self):
        eng = engine(CRASHLOOPING)
        eng.process(status("CrashLoopBackOff"))
        eng.process(gap(T0 + 1))
        assert eng.tick(T0 + 120) == []

    def test_it_fires_once_the_object_is_seen_again(self):
        eng = engine(CRASHLOOPING)
        eng.process(status("CrashLoopBackOff"))
        eng.process(gap(T0 + 1))
        assert len(eng.process(status("CrashLoopBackOff", ts=T0 + 120))) == 1


def node_status(value, ts=T0, name="n1"):
    return Observation(kind="node_status", cluster_id="t", namespace=CLUSTER_SCOPE, name=name,
                       fields={"status": value, "healthy": value == "Ready",
                               "watch_type": "ADDED"}, ts=ts)


NODE_DOWN = {"watch_predicates": [{"kind": "Node", "status_regex": "^NotReady"}]}


class TestObjectsDeletedWhileDisconnected:
    @pytest.mark.parametrize("shadow", [False, True])
    def test_a_held_node_that_is_not_listed_again_is_forgotten(self, shadow):
        eng = engine(NODE_DOWN, shadow)
        states = eng._shadow_states if shadow else eng._states
        eng.process(node_status("NotReady"))
        eng.process(gap(T0 + 1, resource_kind="node_status"))
        eng.process(node_status("Ready", ts=T0 + 10, name="n2"))
        eng.tick(T0 + 11 + engine_module._RELIST_SETTLE)
        assert states == {}

    def test_a_node_listed_again_stays_held_and_does_not_refire(self):
        eng = engine(NODE_DOWN)
        eng.process(node_status("NotReady"))
        eng.process(gap(T0 + 1, resource_kind="node_status"))
        eng.process(node_status("NotReady", ts=T0 + 10))
        eng.tick(T0 + 5000)
        eng.process(node_status("NotReady", ts=T0 + 5001))
        assert len(eng.findings) == 1

    def test_nothing_is_forgotten_while_the_watch_delivers_nothing(self):
        eng = engine(NODE_DOWN)
        eng.process(node_status("NotReady"))
        eng.process(gap(T0 + 1, resource_kind="node_status"))
        eng.tick(T0 + 5000)
        assert len(eng._states) == 1

    def test_a_deleted_pod_does_not_fire_after_the_relist(self):
        eng = engine(CRASHLOOPING)
        eng.process(status("CrashLoopBackOff"))
        eng.process(gap(T0 + 1))
        eng.process(status("Running", ts=T0 + 2, name="web-2"))
        assert eng.tick(T0 + 3 + engine_module._RELIST_SETTLE) == []
        assert eng._states == {}

    def test_a_deleted_object_leaves_no_composite_state(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        eng.process(unhealthy(T0))
        eng.process(gap(T0 + 1))
        eng.process(status("Running", ts=T0 + 2, name="web-2"))
        eng.tick(T0 + 3 + engine_module._RELIST_SETTLE)
        assert [key[2] for key in eng._composites._states] == ["web-2"]


def _pod(name="web-1") -> bytes:
    return json.dumps({"type": "ADDED", "object": {
        "kind": "Pod", "metadata": {"name": name, "namespace": "shop"},
        "status": {"phase": "Running"}}}).encode()


class _Pipe:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, _n):
        return self.chunks.pop(0) if self.chunks else b""


class _Proc:
    def __init__(self, out=()):
        self.stdout, self.stderr, self.returncode = _Pipe(out), _Pipe(()), 0

    async def wait(self):
        return self.returncode


def _run_loop(monkeypatch, args, connections):
    """Run the real `_watch_loop` over `connections` fake kubectl processes, then stop it."""
    seen: list[Observation] = []
    procs = [_Proc(out) for out in connections]

    async def fake_exec(*_a, **_kw):
        if not procs:
            raise asyncio.CancelledError
        return procs.pop(0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(W, "_BACKOFF_INITIAL", 0.001)
    monkeypatch.setattr(W, "_BACKOFF_MAX", 0.001)
    W.reset_stream_health()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(W._watch_loop(args, W._pod_observation, "t", seen.append))
    W.reset_stream_health()
    return seen


class TestTheStreamSaysWhenItDrops:
    def test_the_marker_follows_what_the_connection_delivered(self, monkeypatch):
        seen = _run_loop(monkeypatch, ["get", "pods", "-n", "shop", "--watch"], [[_pod()], []])
        assert [(o.kind, o.namespace) for o in seen] == [
            ("pod_status", "shop"), (WATCH_GAP, "shop")]
        assert seen[-1].fields == {"resource_kind": "pod_status"}

    def test_an_unscoped_stream_covers_every_namespace(self, monkeypatch):
        seen = _run_loop(monkeypatch, ["get", "pods", "-A", "--watch"], [[_pod()]])
        assert (seen[-1].kind, seen[-1].namespace) == (WATCH_GAP, "")

    def test_a_node_stream_marks_node_statuses(self):
        marker = W._gap_marker(["get", "nodes", "--watch"], "t")
        assert marker is not None
        assert marker.fields == {"resource_kind": "node_status"}
        assert marker.namespace != CLUSTER_SCOPE and marker.namespace == ""
        assert W._gap_marker(["get", "events", "-A"], "t") is None


async def test_the_marker_reaches_the_engine_but_not_the_memory(monkeypatch):
    from app import cluster_id
    from app.core.config import settings
    from app.detectors import service
    from app.memory import service as memory_service

    sinks: list = []
    remembered: list = []

    async def fake_start(_cluster, sink):
        sinks.append(sink)
        return []

    for name in ("_engine", "_absence", "_absence_detail", "_last_db_counts"):
        monkeypatch.setattr(service, name, getattr(service, name))
    for flag in ("PREDICTIVE_DETECTION_ENABLED", "PROMQL_DETECTION_ENABLED",
                 "NL_DETECTOR_AUTHORING_ENABLED"):
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(cluster_id, "get_cluster_id", lambda: "t")
    monkeypatch.setattr(W, "start_watchers", fake_start)
    monkeypatch.setattr(memory_service, "enqueue_observation", remembered.append)

    await service.start_sensorium()
    try:
        sinks[0](gap())
        sinks[0](status("Running"))
        assert [o.kind for o in remembered] == ["pod_status"]
    finally:
        await service.stop_sensorium()
