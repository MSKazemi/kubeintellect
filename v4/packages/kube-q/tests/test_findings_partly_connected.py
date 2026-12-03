"""One connected watch stream makes the sensorium `active`; the others may still be down."""
from __future__ import annotations

import os

import pytest
import respx
from httpx import Response

from kube_q.cli import findings_cmd

_PARTIAL = [
    {"name": "get pods -A", "connected": True},
    {"name": "get events -A", "connected": False, "last_error": "events is forbidden"},
]


@pytest.fixture(autouse=True)
def _server(monkeypatch):
    for key in [k for k in os.environ if k.startswith("KUBE_Q_")]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("KUBE_Q_URL", "http://test-server")
    monkeypatch.setenv("COLUMNS", "200")


def _run(findings, capsys):
    respx.get("http://test-server/v1/findings").mock(
        return_value=Response(
            200,
            json={
                "sensorium": "active",
                "detectors": 16,
                "streams": _PARTIAL,
                "findings": findings,
            },
        )
    )
    assert findings_cmd.run([]) == 0
    return " ".join(capsys.readouterr().out.split())


@respx.mock
def test_an_empty_list_with_a_stream_down_is_not_an_all_clear(capsys):
    out = _run([], capsys)
    assert "not an all-clear" in out
    assert "get events -A" in out and "events is forbidden" in out


@respx.mock
def test_a_non_empty_list_says_a_stream_is_down(capsys):
    out = _run([{"playbook": "CrashLoopBackOff", "namespace": "p", "object": "web-1",
                 "evidence": "x", "fired_at": 1781250000.0}], capsys)
    assert "web-1" in out
    assert "get events -A" in out


# ── gaps only the server knows about (a namespace scope, say) ──

_SCOPE = "only these namespaces are watched: payments [SENSORIUM_WATCH_NAMESPACES]"


def _reply(capsys, findings, gaps):
    respx.get("http://test-server/v1/findings").mock(
        return_value=Response(200, json={
            "sensorium": "active", "detectors": 16,
            "streams": [{"name": "get pods -n payments", "connected": True}],
            "findings": findings, "gaps": gaps, "gap_count": len(gaps),
        })
    )
    assert findings_cmd.run([]) == 0
    return " ".join(capsys.readouterr().out.split())


@respx.mock
def test_a_gap_the_server_reports_is_not_an_all_clear(capsys):
    out = _reply(capsys, [], [_SCOPE])
    assert _SCOPE in out
    assert "not an all-clear" in out


@respx.mock
def test_a_gap_the_server_reports_is_shown_above_findings(capsys):
    out = _reply(capsys, [{"playbook": "OOMKilled", "namespace": "payments", "object": "api-1",
                           "evidence": "x", "fired_at": 1781250000.0}], [_SCOPE])
    assert out.index(_SCOPE) < out.index("api-1")


@respx.mock
def test_a_server_with_no_gaps_may_still_say_no_findings(capsys):
    out = _reply(capsys, [], [])
    assert "No findings · 16 detectors watching" in out
    assert "all-clear" not in out and "gap" not in out
