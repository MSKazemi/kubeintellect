"""`/v1/findings` says why its list may be incomplete.

A dashboard shows rows. An empty list produces none, so unless the reply itself carries the
reasons, "nothing was found" and "nothing could be found" look the same. One reason had no
sentence at all: some watch streams connected and some not, which read as plain `active`.
"""
from __future__ import annotations

import asyncio

from app.api.v1.endpoints.findings import list_findings
from app.core.config import settings
from app.detectors import perception


def _state(streams):
    return perception.PerceptionState(
        sensorium=perception.ACTIVE,
        detectors=20,
        predictive=perception.OFF,
        predictive_detectors=0,
        predictive_error=None,
        streams=streams,
    )


def test_a_partly_connected_sensorium_is_a_gap():
    gaps = perception.perception_gaps(
        _state([
            {"name": "pods", "connected": True},
            {"name": "nodes", "connected": False, "last_error": "forbidden"},
        ])
    )
    assert len(gaps) == 1
    assert "nodes" in gaps[0] and "forbidden" in gaps[0]
    assert "pods" not in gaps[0]


def test_all_streams_connected_is_no_gap():
    assert perception.perception_gaps(_state([{"name": "pods", "connected": True}])) == []


def _reply():
    return asyncio.run(list_findings(limit=10, since=0.0))


def test_a_disabled_sensorium_reports_its_gap_on_the_endpoint(monkeypatch):
    monkeypatch.setattr("app.detectors.service._engine", None, raising=False)
    monkeypatch.setattr("app.api.v1.endpoints.findings.get_engine", lambda: None)
    monkeypatch.setattr("app.detectors.service.get_engine", lambda: None)
    reply = _reply()
    assert reply["gap_count"] == len(reply["gaps"]) >= 1
    assert reply["gaps"][0] == reply["sensorium_reason"]


def test_a_watch_scope_reaches_the_endpoint(monkeypatch):
    monkeypatch.setattr("app.api.v1.endpoints.findings.get_engine", lambda: None)
    monkeypatch.setattr("app.detectors.service.get_engine", lambda: None)
    monkeypatch.setattr(settings, "SENSORIUM_WATCH_NAMESPACES", "shop")
    assert any("shop" in gap for gap in _reply()["gaps"])


def test_a_watching_engine_with_nothing_missing_reports_no_gaps(monkeypatch):
    class Engine:
        def recent_findings(self, limit, since):
            return []

    monkeypatch.setattr("app.api.v1.endpoints.findings.get_engine", lambda: Engine())
    monkeypatch.setattr(
        "app.api.v1.endpoints.findings.perception_state",
        lambda _engine: _state([{"name": "pods", "connected": True}]),
    )
    reply = _reply()
    assert reply["gaps"] == [] and reply["gap_count"] == 0
