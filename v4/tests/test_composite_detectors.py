"""Composite detectors: AND (`all_of`), NOT (`none_of`) and a temporal window (#21).

The rule that matters most: a condition the engine has no data about is neither true nor
false, so it never satisfies `none_of` — otherwise "I have not looked" becomes a finding.
"""
from __future__ import annotations

import pytest

from app.detectors.engine import DetectorEngine
from app.detectors.models import parse_detect_block
from app.sensorium.observations import CLUSTER_SCOPE, Observation

T0 = 1_000_000.0

UNHEALTHY = {"kind": "Event", "reason_regex": "^Unhealthy$", "involved_kind": "Pod"}
BACKOFF = {"kind": "Event", "reason_regex": "^BackOff$", "involved_kind": "Pod"}
RUNNING = {"kind": "Pod", "status_regex": "^Running$"}
CRASHLOOP = {"kind": "Pod", "status_regex": "^CrashLoopBackOff$"}

RUNNING_BUT_UNHEALTHY = {"all_of": [RUNNING, UNHEALTHY], "window_seconds": 300}
UNHEALTHY_NOT_CRASHLOOPING = {
    "all_of": [UNHEALTHY], "none_of": [CRASHLOOP], "window_seconds": 300,
}


def status(value, ts=T0, name="web-1", ns="default", watch_type="MODIFIED", kind="pod_status"):
    return Observation(kind=kind, cluster_id="test", namespace=ns, name=name,
                       fields={"status": value, "watch_type": watch_type}, ts=ts)


def event(reason, ts=T0, name="web-1", ns="default", involved_kind="Pod", message="m"):
    return Observation(
        kind="event", cluster_id="test", namespace=ns, name=name,
        fields={"reason": reason, "message": message, "involved_kind": involved_kind,
                "event_type": "Warning"},
        ts=ts,
    )


def engine(raw, **kwargs) -> DetectorEngine:
    block = parse_detect_block("Composite", raw)
    assert block is not None
    return DetectorEngine(detectors=(block,), cluster_id="test", **kwargs)


class TestAnd:
    def test_one_condition_alone_does_not_fire(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        assert eng.process(status("Running")) == []
        eng = engine(RUNNING_BUT_UNHEALTHY)
        assert eng.process(event("Unhealthy")) == []
        assert eng.tick(T0 + 10) == []

    @pytest.mark.parametrize("order", [("status", "event"), ("event", "status")])
    def test_both_conditions_fire_once_in_either_order(self, order):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        feed = {"status": status("Running"), "event": event("Unhealthy")}
        assert eng.process(feed[order[0]]) == []
        fired = eng.process(feed[order[1]])
        assert [(f.playbook, f.namespace, f.object_name) for f in fired] == [
            ("Composite", "default", "web-1")
        ]
        assert "status=Running" in fired[0].evidence
        assert "reason=Unhealthy" in fired[0].evidence
        assert eng.process(event("Unhealthy", ts=T0 + 5)) == []

    def test_conditions_on_different_objects_do_not_combine(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running", name="web-1"))
        assert eng.process(event("Unhealthy", name="web-2")) == []
        assert eng.process(event("Unhealthy", name="web-1", ns="other")) == []

    def test_an_event_about_another_kind_does_not_combine(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        assert eng.process(event("Unhealthy", involved_kind="Service")) == []

    def test_a_status_that_stopped_matching_no_longer_counts(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        eng.process(status("Pending", ts=T0 + 1))
        assert eng.process(event("Unhealthy", ts=T0 + 2)) == []

    def test_protected_namespace_message_is_withheld(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running", ns="kube-system"))
        fired = eng.process(event("Unhealthy", ns="kube-system", message="token=hunter2"))
        assert len(fired) == 1
        assert "hunter2" not in fired[0].evidence


class TestWindow:
    def test_events_inside_the_window_combine(self):
        eng = engine({"all_of": [UNHEALTHY, BACKOFF], "window_seconds": 300})
        eng.process(event("Unhealthy"))
        assert len(eng.process(event("BackOff", ts=T0 + 300))) == 1

    def test_events_further_apart_than_the_window_do_not_combine(self):
        eng = engine({"all_of": [UNHEALTHY, BACKOFF], "window_seconds": 300})
        eng.process(event("Unhealthy"))
        assert eng.process(event("BackOff", ts=T0 + 301)) == []

    def test_a_status_older_than_the_window_still_counts_while_it_holds(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        assert len(eng.process(event("Unhealthy", ts=T0 + 5000))) == 1

    def test_debounce_requires_the_combination_to_still_hold(self):
        eng = engine({**RUNNING_BUT_UNHEALTHY, "debounce_seconds": 60})
        eng.process(status("Running"))
        assert eng.process(event("Unhealthy")) == []
        assert eng.tick(T0 + 59) == []
        assert len(eng.tick(T0 + 60)) == 1
        assert eng.tick(T0 + 61) == []

    def test_an_event_that_leaves_the_window_disarms(self):
        eng = engine({"all_of": [UNHEALTHY], "none_of": [CRASHLOOP],
                      "window_seconds": 30, "debounce_seconds": 60})
        eng.process(status("Running"))
        eng.process(event("Unhealthy"))
        assert eng.tick(T0 + 31) == []
        assert eng.tick(T0 + 60) == []

    def test_a_fired_composite_does_not_refire_each_time_the_window_lapses(self):
        eng = engine({**RUNNING_BUT_UNHEALTHY, "window_seconds": 30})
        eng.process(status("Running"))
        assert len(eng.process(event("Unhealthy"))) == 1
        eng.tick(T0 + 100)
        assert eng.process(event("Unhealthy", ts=T0 + 120)) == []
        # ten quiet minutes later it is a new episode, as for event-armed detectors
        eng.tick(T0 + 800)
        assert len(eng.process(event("Unhealthy", ts=T0 + 801))) == 1

    def test_a_status_change_ends_the_episode_so_a_recurrence_fires(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        assert len(eng.process(event("Unhealthy"))) == 1
        eng.process(status("Pending", ts=T0 + 1))
        assert len(eng.process(status("Running", ts=T0 + 2))) == 1


class TestNot:
    def test_negated_status_that_holds_blocks_the_finding(self):
        eng = engine(UNHEALTHY_NOT_CRASHLOOPING)
        eng.process(status("CrashLoopBackOff"))
        assert eng.process(event("Unhealthy")) == []

    def test_negated_status_that_does_not_hold_allows_it(self):
        eng = engine(UNHEALTHY_NOT_CRASHLOOPING)
        eng.process(status("Running"))
        assert len(eng.process(event("Unhealthy"))) == 1

    def test_unknown_status_is_not_absence(self):
        eng = engine(UNHEALTHY_NOT_CRASHLOOPING)
        assert eng.process(event("Unhealthy")) == []
        assert eng.tick(T0 + 10) == []

    def test_empty_status_is_unknown(self):
        eng = engine(UNHEALTHY_NOT_CRASHLOOPING)
        eng.process(status(""))
        assert eng.process(event("Unhealthy")) == []

    def test_the_finding_fires_once_the_status_becomes_known(self):
        eng = engine(UNHEALTHY_NOT_CRASHLOOPING)
        eng.process(event("Unhealthy"))
        assert len(eng.process(status("Running", ts=T0 + 5))) == 1

    def test_negated_status_appearing_during_debounce_disarms(self):
        eng = engine({**UNHEALTHY_NOT_CRASHLOOPING, "debounce_seconds": 60})
        eng.process(status("Running"))
        eng.process(event("Unhealthy"))
        eng.process(status("CrashLoopBackOff", ts=T0 + 10))
        assert eng.tick(T0 + 60) == []


class TestDeletion:
    def test_deletion_forgets_everything_about_the_object(self):
        eng = engine({**RUNNING_BUT_UNHEALTHY, "debounce_seconds": 60})
        eng.process(status("Running"))
        eng.process(event("Unhealthy"))
        eng.process(status("Running", ts=T0 + 1, watch_type="DELETED"))
        assert eng.tick(T0 + 61) == []
        # a same-named pod starts clean
        assert eng.process(status("Running", ts=T0 + 70)) == []


class TestUnknownPod:
    @pytest.mark.parametrize("value,fires", [("Running", 1), ("Unknown", 0)])
    def test_an_unknown_pod_does_not_satisfy_a_negation(self, value, fires):
        eng = engine(UNHEALTHY_NOT_CRASHLOOPING)
        eng.process(status(value))
        assert len(eng.process(event("Unhealthy", ts=T0 + 1))) == fires

    def test_unknown_does_not_end_an_episode(self):
        eng = engine(RUNNING_BUT_UNHEALTHY)
        eng.process(status("Running"))
        assert len(eng.process(event("Unhealthy", ts=T0 + 1))) == 1
        eng.process(status("Unknown", ts=T0 + 2))
        assert eng.process(status("Running", ts=T0 + 3)) == []


class TestNodes:
    def test_node_event_and_node_status_join_despite_different_namespaces(self):
        eng = engine({
            "all_of": [{"kind": "Event", "reason_regex": "^SystemOOM$", "involved_kind": "Node"}],
            "none_of": [{"kind": "Node", "status_regex": "NotReady"}],
            "window_seconds": 300,
        })
        eng.process(status("NotReady", name="n1", ns="", kind="node_status"))
        assert eng.process(event("SystemOOM", name="n1", involved_kind="Node")) == []
        fired = eng.process(status("Ready", ts=T0 + 1, name="n1", ns="", kind="node_status"))
        assert [(f.namespace, f.object_name) for f in fired] == [(CLUSTER_SCOPE, "n1")]


class TestShadow:
    def test_shadow_composite_never_reaches_the_watchtower(self):
        block = parse_detect_block("Composite", RUNNING_BUT_UNHEALTHY)
        seen = []
        eng = DetectorEngine(detectors=(), shadow_detectors=(block,), cluster_id="test",
                             on_finding=seen.append)
        eng.process(status("Running"))
        assert eng.process(event("Unhealthy")) == []
        assert [f.source for f in eng.shadow_findings] == ["shadow"]
        assert seen == []
        assert list(eng.findings) == []


@pytest.mark.parametrize("raw", [
    pytest.param({"none_of": [CRASHLOOP], "window_seconds": 300}, id="not-alone"),
    pytest.param({"all_of": [], "window_seconds": 300}, id="empty-all"),
    pytest.param({"all_of": UNHEALTHY, "window_seconds": 300}, id="not-a-list"),
    pytest.param({"all_of": [UNHEALTHY]}, id="no-window"),
    pytest.param({"all_of": [UNHEALTHY], "window_seconds": 0}, id="zero-window"),
    pytest.param({"all_of": [UNHEALTHY], "window_seconds": "soon"}, id="bad-window"),
    pytest.param({"all_of": [RUNNING], "window_seconds": 300}, id="no-event"),
    pytest.param({"all_of": [RUNNING, CRASHLOOP, UNHEALTHY], "window_seconds": 300},
                 id="two-statuses"),
    pytest.param({"all_of": [UNHEALTHY], "none_of": [BACKOFF], "window_seconds": 300},
                 id="negated-event"),
    pytest.param({"all_of": [{"kind": "Event", "reason_regex": "^X$"}], "window_seconds": 300},
                 id="event-without-involved-kind"),
    pytest.param({"all_of": [{"kind": "Event", "involved_kind": "Pod"}], "window_seconds": 300},
                 id="event-matching-anything"),
    pytest.param({"all_of": [{**UNHEALTHY, "mesage_regex": "x"}], "window_seconds": 300},
                 id="misspelled-field"),
    pytest.param({"all_of": [{**UNHEALTHY, "involved_kind": "Node"}], "none_of": [CRASHLOOP],
                  "window_seconds": 300}, id="mixed-object-kinds"),
    pytest.param({"all_of": [UNHEALTHY, "BackOff"], "window_seconds": 300}, id="non-mapping"),
    pytest.param({"all_of": [{**UNHEALTHY, "reason_regex": "^Un healthy$"}],
                  "window_seconds": 300}, id="dead-condition"),
    pytest.param({"all_of": [UNHEALTHY], "window_seconds": 300, "watch_predicates": [RUNNING]},
                 id="mixed-with-watch"),
    pytest.param({"all_of": [UNHEALTHY], "window_seconds": 300, "promql": ["up == 0"]},
                 id="mixed-with-promql"),
])
def test_a_composite_that_cannot_be_evaluated_as_written_is_refused(raw):
    assert parse_detect_block("Composite", raw) is None
