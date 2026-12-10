"""A source that could not be read must not be reported as an answer.

Three places did: the digest called a window quiet while the flight recorder was losing
events, promote/demote answered "not found" when the detector store could not be reached,
and some validation scripts turned a failed query into a result.
"""
from __future__ import annotations

import asyncio
import importlib.util
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from app.api.v1.endpoints import detectors as ep
from app.core.config import settings
from app.db import flight_recorder as fr
from app.detectors import review
from app.digest.builder import build_digest
from app.memory import service
from fastapi import HTTPException

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


# ── Digest ──────────────────────────────────────────────────────────────────────

class _LogPool:
    """Rows for the decision_log query, nothing for the episodes query."""

    def __init__(self, rows: list):
        self.rows = rows

    async def fetch(self, sql, *args):
        return self.rows if "decision_log" in sql else []


def _digest(rows: list | None = None) -> dict:
    with patch("app.memory.service._pool", _LogPool(rows or [])):
        with patch.multiple(
            settings, FLIGHT_RECORDER_ENABLED=True, USE_SQLITE=False, WATCHTOWER_ENABLED=True
        ):
            return asyncio.run(build_digest(24.0))


@pytest.fixture
def watching(monkeypatch):
    """A connected watch stream and a healthy recorder: the state that may be called quiet."""
    from app.detectors import service as detector_service
    from app.sensorium import k8s_watcher
    from app.sensorium.k8s_watcher import StreamHealth, reset_stream_health

    class _Engine:
        detectors = tuple(range(20))
        trend_blind_since = None
        last_trend_error = None

    reset_stream_health()
    monkeypatch.setattr(detector_service, "_engine", _Engine())
    health = StreamHealth("get pods -A")
    health.connected = True
    k8s_watcher._streams["get pods -A"] = health
    monkeypatch.setattr(fr, "_state", "ready")
    monkeypatch.setattr(fr, "_pending_gaps", {})
    yield
    reset_stream_health()


class TestTheDigestSeesARecorderThatIsLosingEvents:
    def test_a_healthy_recorder_is_still_quiet(self, watching):
        d = _digest()
        assert d["degraded_reasons"] == []
        assert d["summary"] == "Quiet watch: no findings in the last 24h."

    def test_an_unreachable_recorder_is_not_quiet(self, watching, monkeypatch):
        monkeypatch.setattr(fr, "_state", "unavailable")
        d = _digest()
        assert d["degraded"] is True
        assert "Quiet watch" not in d["summary"]
        assert any("not being recorded" in r for r in d["degraded_reasons"])

    def test_losses_not_yet_written_are_counted(self, watching, monkeypatch):
        monkeypatch.setattr(fr, "_pending_gaps", {"a": (2, "x"), "b": (3, "y")})
        d = _digest()
        assert "Quiet watch" not in d["summary"]
        assert any(r.startswith("5 recorded event(s)") for r in d["degraded_reasons"])

    def test_a_gap_record_in_the_window_is_not_quiet(self, watching):
        gap = {
            "episode_id": "findings:c1",
            "kind": fr.GAP_KIND,
            "payload": {"dropped": 4, "reason": "insert failed"},
            "created_at": datetime.now(tz=UTC),
        }
        d = _digest([gap])
        assert "Quiet watch" not in d["summary"]
        assert any("lost 4 event(s)" in r for r in d["degraded_reasons"])


# ── Detector review ─────────────────────────────────────────────────────────────

class _BrokenStore:
    async def fetchrow(self, *_a):
        raise RuntimeError("connection reset")

    async def execute(self, *_a):
        raise RuntimeError("connection reset")


class _NoSuchRow:
    async def fetchrow(self, *_a):
        return None

    async def execute(self, *_a):
        return "UPDATE 0"


@pytest.fixture
def operator(mocker):
    mocker.patch.object(ep.settings, "NL_DETECTOR_AUTHORING_ENABLED", True)
    mocker.patch.object(ep, "get_user_role", return_value="operator")


@pytest.mark.parametrize("pool", [None, _BrokenStore()], ids=["no-pool", "query-fails"])
@pytest.mark.parametrize("action", [ep.promote_detector, ep.demote_detector], ids=["promote", "demote"])
async def test_an_unreachable_store_is_503_not_404(mocker, operator, pool, action):
    mocker.patch.object(service, "_pool", pool)
    with pytest.raises(HTTPException) as exc:
        await action("nl:oom", request=object())
    assert exc.value.status_code == 503
    assert "not confirmed" in exc.value.detail


@pytest.mark.parametrize("action", [ep.promote_detector, ep.demote_detector], ids=["promote", "demote"])
async def test_a_detector_that_does_not_exist_is_still_404(mocker, operator, action):
    mocker.patch.object(service, "_pool", _NoSuchRow())
    with pytest.raises(HTTPException) as exc:
        await action("nl:ghost", request=object())
    assert exc.value.status_code == 404


async def test_demote_raises_rather_than_returning_false(mocker):
    mocker.patch.object(service, "_pool", None)
    with pytest.raises(review.DetectorStoreUnavailable):
        await review.demote_candidate("nl:oom", reviewer="admin")


# ── Scripts that print results ──────────────────────────────────────────────────

def _load(relative: str):
    spec = importlib.util.spec_from_file_location(Path(relative).stem, _SCRIPTS / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _unreachable(*args, **kwargs):
    return subprocess.CompletedProcess(args, 1, stdout="", stderr="connection refused")


@pytest.mark.parametrize(
    "script, function",
    [("aci_token_ab.py", "_raw"), ("opsmembench_live_probe.py", "_kubectl")],
)
def test_a_failed_kubectl_is_not_measured(monkeypatch, script, function):
    module = _load(script)
    monkeypatch.setenv("KUBECONFIG_PATH", "/nonexistent")
    monkeypatch.setattr(module.subprocess, "run", _unreachable)
    with pytest.raises(SystemExit) as exc:
        getattr(module, function)("kubectl get pods -n demo")
    assert "connection refused" in str(exc.value.code)


def test_the_transactional_probe_changes_nothing_when_it_cannot_read_replicas(monkeypatch):
    module = _load("aci_transactional_probe.py")
    # main() assigns this setting; registering it first restores it afterwards.
    monkeypatch.setattr(module.settings, "KUBECONFIG_PATH", module.settings.KUBECONFIG_PATH)
    commands: list[str] = []

    def _kubectl(cmd: str) -> str:
        commands.append(cmd)
        return "Error: connection refused"

    def _must_not_run(*args, **kwargs):
        raise AssertionError("a write was attempted without a known restore target")

    monkeypatch.setattr(module, "_kubectl", _kubectl)
    monkeypatch.setattr(module, "execute_transactional", _must_not_run)
    assert module.main() == 2
    assert all(c.startswith("get ") for c in commands)


def test_lead_time_gives_no_verdict_when_prometheus_cannot_be_asked(monkeypatch):
    module = _load("validate/f1_lead_time.py")
    monkeypatch.setattr(module, "query_prometheus_series", lambda *a: ([], "connection refused"))
    with pytest.raises(SystemExit) as exc:
        module._oom_count()
    assert "INVALID" in str(exc.value.code)


async def test_lead_time_stops_on_a_blind_trend_sweep(monkeypatch, capsys):
    module = _load("validate/f1_lead_time.py")

    class _BlindEngine:
        trend_blind_since = 1.0
        last_trend_error = "connection refused"

        def __init__(self, **_kwargs):
            pass

        async def evaluate_trends(self, now=None):
            return []

    monkeypatch.setenv("PROMETHEUS_URL", "http://prometheus.invalid")
    monkeypatch.setattr(module, "DetectorEngine", _BlindEngine)
    assert await module.main() == 2
    out = capsys.readouterr().out
    assert "INVALID" in out
    assert "=== RESULT ===" not in out
