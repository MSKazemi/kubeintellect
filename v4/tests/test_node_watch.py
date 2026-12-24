"""Nodes are watched, and a node the watcher cannot read is never reported as healthy.

The sensorium streamed pods and events only, while `node_not_ready.yaml` declared a `Node`
predicate that nothing could ever feed: a NotReady node was noticed through an Event or PromQL, or
not at all.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from app.core.config import settings
from app.detectors import engine as engine_module
from app.detectors.engine import DetectorEngine, _promql_target, load_detectors
from app.detectors.models import Finding, parse_detect_block
from app.detectors.perception import ACTIVE, PerceptionState, perception_gaps
from app.sensorium import k8s_watcher as W
from app.sensorium.observations import CLUSTER_SCOPE

_CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect"


def _node(ready: str | None = "True", name: str = "n1", watch_type: str = "MODIFIED",
          unschedulable: bool = False, **conditions: str) -> dict:
    conds = [{"type": k, "status": v} for k, v in conditions.items()]
    if ready is not None:
        conds.append({"type": "Ready", "status": ready})
    return {"type": watch_type, "object": {
        "kind": "Node",
        "metadata": {"name": name, "uid": "u1", "resourceVersion": "7"},
        "spec": {"unschedulable": True} if unschedulable else {},
        "status": {"conditions": conds},
    }}


def _node_obs(ts: float | None = None, **kwargs):
    obs = W._node_observation(_node(**kwargs), "c1")
    assert obs is not None
    if ts is not None:
        object.__setattr__(obs, "ts", ts)
    return obs


def _node_event(reason: str, ts: float | None = None, name: str = "n1"):
    obs = W._event_observation({"object": {
        "kind": "Event", "type": "Warning", "reason": reason, "message": "m",
        "involvedObject": {"kind": "Node", "name": name},
        "metadata": {"namespace": "default"},
        "lastTimestamp": datetime.fromtimestamp(time.time(), UTC).isoformat(),
    }}, "c1")
    assert obs is not None
    if ts is not None:
        object.__setattr__(obs, "ts", ts)
    return obs


def _shipped_node_engine() -> DetectorEngine:
    block = next(d for d in load_detectors() if d.playbook == "NodeNotReady")
    return DetectorEngine(detectors=(block,), cluster_id="c1")


# ── The stream ────────────────────────────────────────────────────────────────

class TestNodesAreWatched:
    @pytest.mark.parametrize("scope", ["", "prod,payments"])
    def test_one_cluster_wide_node_stream_whatever_the_namespace_scope(self, monkeypatch, scope):
        monkeypatch.setattr(settings, "SENSORIUM_WATCH_NAMESPACES", scope)
        nodes = [(n, a) for n, a, _f in W._watch_specs() if "nodes" in a]
        assert [n for n, _a in nodes] == ["get nodes"]
        args = nodes[0][1]
        assert args[:2] == ["get", "nodes"] and "-n" not in args and "-A" not in args
        assert "--watch" in args and "--output-watch-events=true" in args

    def test_a_scoped_gap_does_not_claim_nodes_were_not_perceived(self):
        gaps = perception_gaps(PerceptionState(
            ACTIVE, 1, "off", 0, None, [], watch_namespaces=("prod",)))
        assert any("no pod or event outside them" in g for g in gaps), gaps


class TestNodeStatus:
    @pytest.mark.parametrize("kwargs,status,healthy", [
        ({"ready": "True"}, "Ready", True),
        ({"ready": "False"}, "NotReady", False),
        ({"ready": "Unknown"}, "Unknown", False),
        ({"ready": None}, "Unknown", False),
        ({"ready": "garbage"}, "Unknown", False),
        ({"ready": "True", "unschedulable": True}, "Ready,SchedulingDisabled", True),
        ({"ready": "False", "unschedulable": True}, "NotReady,SchedulingDisabled", False),
        ({"ready": "True", "DiskPressure": "True"}, "Ready", False),
        ({"ready": "True", "MemoryPressure": "Unknown"}, "Ready", False),
        ({"ready": "True", "DiskPressure": "False"}, "Ready", True),
    ])
    def test_status_and_health(self, kwargs, status, healthy):
        obs = _node_obs(**kwargs)
        assert (obs.kind, obs.namespace, obs.name) == ("node_status", CLUSTER_SCOPE, "n1")
        assert obs.fields["status"] == status
        assert obs.fields["healthy"] is healthy

    def test_deletion_is_carried(self):
        assert _node_obs(watch_type="DELETED").fields["watch_type"] == "DELETED"

    def test_other_documents_are_ignored(self):
        assert W._node_observation({"object": {"kind": "Status"}}, "c1") is None

    def test_a_node_event_is_filed_where_the_node_status_is(self):
        assert _node_event("NodeNotReady").namespace == CLUSTER_SCOPE


# ── Permission ────────────────────────────────────────────────────────────────

_FORBIDDEN = (
    b'Error from server (Forbidden): nodes is forbidden: User "system:serviceaccount:ki:sa" '
    b'cannot list resource "nodes" in API group "" at the cluster scope\n'
)


class _Pipe:
    def __init__(self, chunks, hang=False):
        self.chunks, self.hang = list(chunks), hang

    async def read(self, _n):
        if self.chunks:
            return self.chunks.pop(0)
        if self.hang:
            await asyncio.Event().wait()
        return b""


class _SlowPipe(_Pipe):
    """The bytes arrive only after the process has already been waited for."""

    async def read(self, n):
        await asyncio.sleep(0.01)
        return await super().read(n)


class _Proc:
    def __init__(self, out=(), err=(), rc=1, hang=False):
        self.stdout, self.stderr, self.returncode = _Pipe(out, hang), _Pipe(err), rc

    async def wait(self):
        await asyncio.sleep(0)
        return self.returncode


def _run_watchers(monkeypatch, make_proc, until, sink=None):
    """Run the real `start_watchers` against fake kubectl processes until `until()` holds."""
    async def fake_exec(_program, *args, **_kw):
        return make_proc(args)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(W, "_BACKOFF_INITIAL", 0.001)
    monkeypatch.setattr(W, "_BACKOFF_MAX", 0.001)

    async def go():
        tasks = await W.start_watchers("c1", sink or (lambda o: None))
        try:
            for _ in range(500):
                await asyncio.sleep(0.002)
                if until():
                    break
            return {s["name"]: s for s in W.stream_health()}
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return asyncio.run(go())


class TestNoPermissionToReadNodes:
    def test_it_says_so_loudly_once_and_keeps_watching_the_rest(self, monkeypatch, caplog):
        spawned: list[str] = []

        def make(args):
            spawned.append(args[1])
            if args[1] == "nodes":
                return _Proc(err=[_FORBIDDEN])
            return _Proc(rc=0, hang=True)

        with caplog.at_level(logging.DEBUG):
            health = _run_watchers(monkeypatch, make, lambda: spawned.count("nodes") >= 4)

        assert spawned.count("nodes") >= 4, "a denied node watch must be retried"
        loud = [r for r in caplog.records
                if r.levelno >= logging.ERROR and "NOT watching Nodes" in r.getMessage()]
        assert len(loud) == 1, [r.getMessage() for r in loud]
        noisy = [r for r in caplog.records
                 if r.levelno >= logging.WARNING and "get nodes" in r.getMessage()]
        assert len(noisy) == 1, "the denial must not repeat as a warning on every retry"
        assert health["get pods -A"]["connected"] and health["get events -A"]["connected"]
        assert health["get nodes"]["connected"] is False
        assert "forbidden" in health["get nodes"]["last_error"]
        gaps = perception_gaps(PerceptionState(
            ACTIVE, 1, "off", 0, None, list(health.values())))
        assert any("get nodes" in g and "forbidden" in g for g in gaps), gaps

    def test_a_reason_that_arrives_after_the_exit_is_still_read(self, monkeypatch, caplog):
        spawned: list[str] = []

        def make(args):
            spawned.append(args[1])
            if args[1] != "nodes":
                return _Proc(rc=0, hang=True)
            proc = _Proc()
            proc.stderr = _SlowPipe([_FORBIDDEN])
            return proc

        with caplog.at_level(logging.DEBUG):
            health = _run_watchers(monkeypatch, make, lambda: spawned.count("nodes") >= 3)

        assert "forbidden" in health["get nodes"]["last_error"]
        noisy = [r for r in caplog.records
                 if r.levelno >= logging.WARNING and "get nodes" in r.getMessage()]
        assert len(noisy) == 1, [r.getMessage() for r in noisy]
        assert "NOT watching Nodes" in noisy[0].getMessage()

    def test_a_stderr_that_never_closes_does_not_hold_the_reconnect(self, monkeypatch):
        spawned: list[str] = []
        monkeypatch.setattr(W, "_STDERR_GRACE", 0.001)

        def make(args):
            spawned.append(args[1])
            if args[1] != "nodes":
                return _Proc(rc=0, hang=True)
            proc = _Proc()
            proc.stderr = _Pipe([], hang=True)
            return proc

        _run_watchers(monkeypatch, make, lambda: spawned.count("nodes") >= 3)
        assert spawned.count("nodes") >= 3

    def test_a_spawned_kubectl_that_has_delivered_no_node_is_not_connected(self, monkeypatch):
        """Every cluster has a node, so silence means nothing is known about any of them."""
        health = _run_watchers(
            monkeypatch, lambda args: _Proc(rc=0, hang=True),
            lambda: len(W.stream_health()) == 3)
        assert health["get nodes"]["connected"] is False
        assert health["get nodes"]["last_error"]
        assert health["get pods -A"]["connected"] is True, "an empty namespace is a quiet one"

    def test_the_first_node_connects_the_stream(self, monkeypatch):
        doc = json.dumps(_node("False")).encode()
        seen: list = []

        def make(args):
            if args[1] == "nodes":
                return _Proc(out=[doc], rc=0, hang=True)
            return _Proc(rc=0, hang=True)

        health = _run_watchers(monkeypatch, make, lambda: bool(seen), sink=seen.append)
        assert health["get nodes"]["connected"] is True
        assert health["get nodes"]["last_error"] is None
        assert [(o.kind, o.fields["status"]) for o in seen] == [("node_status", "NotReady")]


# ── Detection ─────────────────────────────────────────────────────────────────

class TestTheShippedNodeDetector:
    def test_a_not_ready_node_with_no_event_fires_once(self):
        eng = _shipped_node_engine()
        assert eng.process(_node_obs(ready="False", ts=1000.0)) == []
        fired = eng.tick(1400.0)
        assert [(f.namespace, f.object_name) for f in fired] == [(CLUSTER_SCOPE, "n1")]

    def test_event_and_status_are_one_finding(self):
        eng = _shipped_node_engine()
        eng.process(_node_event("NodeNotReady", ts=1000.0))
        eng.process(_node_obs(ready="Unknown", ts=1001.0))
        eng.tick(1400.0)
        assert len(eng.findings) == 1

    @pytest.mark.parametrize("change", [{"watch_type": "DELETED", "ready": "False"},
                                        {"ready": "True"}])
    def test_removal_or_recovery_disarms(self, change):
        eng = _shipped_node_engine()
        eng.process(_node_obs(ready="False", ts=1000.0))
        eng.process(_node_obs(ts=1010.0, **change))
        assert eng.tick(1400.0) == []

    def test_recovery_disarms_what_an_event_armed(self):
        eng = _shipped_node_engine()
        eng.process(_node_event("NodeNotReady", ts=1000.0))
        eng.process(_node_obs(ready="True", ts=1010.0))
        assert eng.tick(1400.0) == []

    def test_ready_under_pressure_does_not_contradict_a_pressure_event(self):
        eng = _shipped_node_engine()
        eng.process(_node_event("NodeHasDiskPressure", ts=1000.0))
        eng.process(_node_obs(ready="True", DiskPressure="True", ts=1010.0))
        assert len(eng.tick(1400.0)) == 1

    def test_unknown_does_not_count_as_recovered(self):
        block = parse_detect_block("Down", {
            "watch_predicates": [{"kind": "Node", "status_regex": "^NotReady"}],
            "debounce_seconds": 300,
        })
        eng = DetectorEngine(detectors=(block,), cluster_id="c1")
        eng.process(_node_obs(ready="False", ts=1000.0))
        eng.process(_node_obs(ready="Unknown", ts=1010.0))
        assert len(eng.tick(1400.0)) == 1

    def test_a_node_still_down_does_not_fire_again_on_a_relist(self):
        eng = _shipped_node_engine()
        eng.process(_node_obs(ready="False", ts=1000.0))
        eng.tick(1400.0)
        quiet = 1400.0 + engine_module._EVENT_ARM_TTL + 100
        eng.tick(quiet)
        eng.process(_node_obs(ready="False", ts=quiet + 1))
        eng.tick(quiet + 500)
        assert len(eng.findings) == 1

    def test_it_fires_again_after_a_real_recovery(self):
        eng = _shipped_node_engine()
        eng.process(_node_obs(ready="False", ts=1000.0))
        eng.tick(1400.0)
        eng.process(_node_obs(ready="True", ts=1500.0))
        eng.process(_node_obs(ready="False", ts=1600.0))
        eng.tick(2000.0)
        assert len(eng.findings) == 2

    def test_shadow_detectors_follow_the_same_rules(self):
        block = next(d for d in load_detectors() if d.playbook == "NodeNotReady")
        eng = DetectorEngine(detectors=(), shadow_detectors=(block,), cluster_id="c1")
        eng.process(_node_obs(ready="False", ts=1000.0))
        eng.process(_node_obs(ready="True", ts=1010.0))
        assert eng._shadow_states == {}

    def test_a_promql_node_series_is_the_same_object_as_the_watched_one(self):
        series = {"metric": {"node": "n1", "namespace": "monitoring", "condition": "Ready"}}
        assert _promql_target(series) == (CLUSTER_SCOPE, "n1")

    def test_a_pod_series_keeps_its_namespace(self):
        series = {"metric": {"pod": "web", "node": "n1", "namespace": "shop"}}
        assert _promql_target(series) == ("shop", "web")


_EXPORTER = {"namespace": "monitoring", "pod": "kube-state-metrics-0", "instance": "10.0.0.1:8080"}


class TestANodeMetricIsFiledUnderItsNode:
    CONDITION = 'kube_node_status_condition{condition="Ready",status="true"} == 0'

    def _series(self, node: str, name: str | None = "kube_node_status_condition") -> dict:
        labels = {**_EXPORTER, "node": node}
        if name:
            labels["__name__"] = name
        return {"metric": labels, "value": [1700000000.0, "0"]}

    def test_the_exporter_pod_label_does_not_name_the_object(self):
        assert _promql_target(self._series("n1"), self.CONDITION) == (CLUSTER_SCOPE, "n1")

    def test_a_dropped_metric_name_is_read_from_the_query(self):
        query = f"max_over_time({self.CONDITION.split(' ==')[0]}[5m]) == 0"
        assert _promql_target(self._series("n1", name=None), query) == (CLUSTER_SCOPE, "n1")

    @pytest.mark.parametrize("name,query", [
        ("kube_pod_info", "kube_pod_info"),
        (None, "kube_pod_info * on(node) group_left kube_node_info"),
        ("node_namespace_pod_container:container_memory_rss",
         "node_namespace_pod_container:container_memory_rss"),
    ])
    def test_a_pod_series_with_a_node_label_stays_a_pod(self, name, query):
        series = self._series("n1", name=name)
        assert _promql_target(series, query) == ("monitoring", "kube-state-metrics-0")

    def test_two_bad_nodes_are_two_findings(self, monkeypatch):
        result = ([self._series("n1"), self._series("n2")], None)
        monkeypatch.setattr(engine_module, "query_prometheus_vector", lambda q: result)
        block = parse_detect_block("Down", {"promql": [self.CONDITION], "debounce_seconds": 0})
        eng = DetectorEngine(detectors=(block,), cluster_id="c1")
        fired = asyncio.run(eng.evaluate_promql(now=1000.0))
        assert sorted((f.namespace, f.object_name) for f in fired) == [
            (CLUSTER_SCOPE, "n1"), (CLUSTER_SCOPE, "n2")]

    def test_a_trend_series_follows_the_same_rule(self):
        series = self._series("n1")
        assert engine_module._series_target(series, None, self.CONDITION) == (CLUSTER_SCOPE, "n1")


class TestUnknownInAComposite:
    RAW = {
        "all_of": [{"kind": "Event", "reason_regex": "^Rebooted$", "involved_kind": "Node"}],
        "none_of": [{"kind": "Node", "status_regex": "NotReady"}],
        "window_seconds": 300,
    }

    @pytest.mark.parametrize("ready,fires", [("True", 1), ("False", 0), ("Unknown", 0)])
    def test_an_unknown_node_does_not_satisfy_a_negation(self, ready, fires):
        eng = DetectorEngine(detectors=(parse_detect_block("C", self.RAW),), cluster_id="c1")
        eng.process(_node_obs(ready=ready, ts=1000.0))
        assert len(eng.process(_node_event("Rebooted", ts=1001.0))) == fires

    def test_unknown_does_not_end_an_episode(self):
        raw = {
            "all_of": [{"kind": "Node", "status_regex": "^NotReady"},
                       {"kind": "Event", "reason_regex": "^Rebooted$", "involved_kind": "Node"}],
            "window_seconds": 300,
        }
        eng = DetectorEngine(detectors=(parse_detect_block("C", raw),), cluster_id="c1")
        eng.process(_node_obs(ready="False", ts=1000.0))
        assert len(eng.process(_node_event("Rebooted", ts=1001.0))) == 1
        eng.process(_node_obs(ready="Unknown", ts=1002.0))
        assert eng.process(_node_obs(ready="False", ts=1003.0)) == []


# ── What the watchtower may do with a node ────────────────────────────────────

class TestANodeIsClusterScoped:
    def test_never_above_investigate(self, monkeypatch):
        from app.autonomy.ladder import a3_allowed, level_for_namespace

        monkeypatch.setattr(settings, "AUTONOMY_LEVEL", "A3")
        monkeypatch.setattr(settings, "AUTONOMY_A3_ALLOWLIST", "NodeNotReady/*")
        assert level_for_namespace(CLUSTER_SCOPE) == "A1"
        assert a3_allowed("NodeNotReady", CLUSTER_SCOPE) is False

    def test_the_investigation_is_not_bound_to_a_namespace_that_does_not_exist(self, monkeypatch):
        from app import cluster_id
        from app.autonomy import watchtower

        turns: list[tuple[str, str | None]] = []

        async def fake_turn(ask, session_id, *, auto_approve, bound_namespace=None):
            turns.append((ask, bound_namespace))
            raise RuntimeError("stop here")

        monkeypatch.setattr(watchtower, "_run_turn", fake_turn)
        monkeypatch.setattr(watchtower, "_semaphore", None)
        monkeypatch.setattr(cluster_id, "resolve_at_startup", lambda: None)
        monkeypatch.setattr(settings, "SESSION_IDENTITY_ENABLED", False)
        finding = Finding(playbook="NodeNotReady", cluster_id="c1", namespace=CLUSTER_SCOPE,
                          object_name="n1", evidence="node status=NotReady")
        asyncio.run(watchtower._investigate(finding, "A1"))
        assert [bound for _ask, bound in turns] == ["default"]
        assert "in namespace" not in turns[0][0]

    def test_a_namespace_called_cluster_is_an_ordinary_namespace(self, monkeypatch):
        from app.autonomy.ladder import a3_allowed, level_for_namespace

        monkeypatch.setattr(settings, "AUTONOMY_LEVEL", "A3")
        monkeypatch.setattr(settings, "AUTONOMY_NAMESPACE_LEVELS", "")
        monkeypatch.setattr(settings, "AUTONOMY_A3_ALLOWLIST", "CrashLoopBackOff/*")
        assert re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", CLUSTER_SCOPE) is None
        assert level_for_namespace("cluster") == "A3"
        assert a3_allowed("CrashLoopBackOff", "cluster") is True

    @pytest.mark.parametrize("kind", ["PersistentVolume", "ClusterRole", "Namespace"])
    def test_an_event_about_any_cluster_scoped_object_does_not_inherit_default(
            self, monkeypatch, kind):
        from app.autonomy.ladder import a3_allowed

        obs = W._event_observation({"object": {
            "kind": "Event", "type": "Warning", "reason": "VolumeFailedDelete", "message": "m",
            "involvedObject": {"kind": kind, "name": "thing"},
            "metadata": {"namespace": "default"},
        }}, "c1")
        assert obs is not None
        assert obs.namespace == CLUSTER_SCOPE
        monkeypatch.setattr(settings, "AUTONOMY_LEVEL", "A3")
        monkeypatch.setattr(settings, "AUTONOMY_A3_ALLOWLIST", "X/*")
        assert a3_allowed("X", obs.namespace) is False

    def test_the_cluster_scope_override_is_not_reported_as_dead(self, monkeypatch):
        from app.autonomy.ladder import level_for_namespace
        from app.core.config_audit import autonomy_override_problems

        monkeypatch.setattr(settings, "AUTONOMY_NAMESPACE_LEVELS", f"{CLUSTER_SCOPE}=A0")
        assert autonomy_override_problems() == []
        assert level_for_namespace(CLUSTER_SCOPE) == "A0"


# ── Event time ────────────────────────────────────────────────────────────────

def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat()


def _pod_event(happened: float, **extra) -> dict:
    return {"object": {
        "kind": "Event", "type": "Warning", "reason": "Unhealthy", "message": "m",
        "involvedObject": {"kind": "Pod", "name": "web-1", "namespace": "default"},
        "metadata": {}, "lastTimestamp": _iso(happened), **extra,
    }}


class TestEventsCountFromWhenTheyHappened:
    RAW = {
        "all_of": [{"kind": "Pod", "status_regex": "^Running$"},
                   {"kind": "Event", "reason_regex": "^Unhealthy$", "involved_kind": "Pod"}],
        "window_seconds": 60,
    }

    def _engine(self) -> DetectorEngine:
        eng = DetectorEngine(detectors=(parse_detect_block("C", self.RAW),), cluster_id="c1")
        eng.process(W.Observation(kind="pod_status", cluster_id="c1", namespace="default",
                                  name="web-1", fields={"status": "Running"}))
        return eng

    @pytest.fixture(autouse=True)
    def _long_running_watcher(self, monkeypatch):
        monkeypatch.setattr(W, "_watch_epoch", time.time() - 3600)

    def test_a_replayed_event_older_than_the_window_does_not_count(self):
        obs = W._event_observation(_pod_event(time.time() - 600), "c1")
        assert self._engine().process(obs) == []

    def test_a_recent_event_counts(self):
        obs = W._event_observation(_pod_event(time.time() - 5), "c1")
        assert len(self._engine().process(obs)) == 1

    def test_a_series_event_is_dated_from_its_last_occurrence(self):
        now = time.time()
        doc = _pod_event(now, series={"lastObservedTime": _iso(now - 5)},
                         eventTime=_iso(now - 600))
        doc["object"]["lastTimestamp"] = None
        assert len(self._engine().process(W._event_observation(doc, "c1"))) == 1

    def test_a_replay_does_not_age_a_newer_match(self):
        eng = DetectorEngine(detectors=(parse_detect_block("C", self.RAW),), cluster_id="c1")
        now = time.time()
        eng.process(W._event_observation(_pod_event(now - 5), "c1"))
        eng.process(W._event_observation(_pod_event(now - 600), "c1"))
        status = W.Observation(kind="pod_status", cluster_id="c1", namespace="default",
                               name="web-1", fields={"status": "Running"})
        assert len(eng.process(status)) == 1

    def test_a_clock_ahead_of_ours_does_not_stretch_the_window(self):
        obs = W._event_observation(_pod_event(time.time() + 3600), "c1")
        assert obs.event_time <= obs.ts


# ── RBAC ──────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(shutil.which("helm") is None, reason="needs a real helm to render the chart")
class TestTheChartLetsTheServerWatchNodes:
    def test_the_default_install_binds_a_read_only_node_grant_to_the_server(self):
        proc = subprocess.run(["helm", "template", "t", str(_CHART)], capture_output=True,
                              text=True, encoding="utf-8", timeout=120)
        assert proc.returncode == 0, proc.stderr
        docs = [d for d in yaml.safe_load_all(proc.stdout) if d]
        sa = yaml.safe_load((_CHART / "values.yaml").read_text(encoding="utf-8"))
        server = sa["serviceAccount"]["name"]
        bound = {d["roleRef"]["name"] for d in docs if d["kind"] == "ClusterRoleBinding"
                 and any(s["name"] == server for s in d["subjects"])}
        verbs = {v for d in docs if d["kind"] == "ClusterRole" and d["metadata"]["name"] in bound
                 for r in d["rules"] if "" in r["apiGroups"] and "nodes" in r["resources"]
                 for v in r["verbs"]}
        assert verbs == {"get", "list", "watch"}
