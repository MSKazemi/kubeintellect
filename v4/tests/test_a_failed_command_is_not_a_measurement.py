"""A script must not turn a failed command into a number or a PASS.

Three scripts read a subprocess's output without reading its exit status: the doc-claims gate
took pytest's "N tests collected" from a collection that had errored (and ruff's file count from
a run that could not parse a file), and two live probes treated the empty output or the error
message of a failed `kubectl` as cluster state.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered before exec so a module-level @dataclass can resolve cls.__module__.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _answer(monkeypatch, returncode: int, stdout: str = "", stderr: str = "") -> None:
    def fake_run(cmd, *args, **kwargs):
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)


class TestTheDocClaimsGate:
    @pytest.fixture
    def checker(self, monkeypatch):
        module = _load("check_doc_claims")
        # Only the measured command is under test, not the `git ls-files` calls around it.
        monkeypatch.setattr(module, "_files_on_disk_only", lambda *a: [])
        monkeypatch.setattr(module, "_evaluation_harness_tests", lambda *a: [])
        monkeypatch.setattr(module, "_files_this_tree_ships", lambda *a: {Path("x.py")})
        return module

    def test_a_collection_with_errors_has_no_count(self, checker, monkeypatch, tmp_path):
        _answer(monkeypatch, 2, "5 tests collected, 1 error in 0.10s\n")
        assert checker._collect_count(tmp_path) is None

    def test_a_clean_collection_is_counted(self, checker, monkeypatch, tmp_path):
        _answer(monkeypatch, 0, "5 tests collected in 0.10s\n")
        assert checker._collect_count(tmp_path) == 5

    def test_a_ruff_error_has_no_drift_count(self, checker, monkeypatch):
        _answer(monkeypatch, 2, "1 file would be reformatted\n", "error: Failed to parse y.py\n")
        assert checker._format_drift_count() is None

    def test_drift_is_still_counted(self, checker, monkeypatch):
        _answer(monkeypatch, 1, "1 file would be reformatted\n")
        assert checker._format_drift_count() == 1


class TestTheLiveProbes:
    @pytest.fixture(autouse=True)
    def _kubeconfig(self, monkeypatch, tmp_path):
        monkeypatch.setenv("KUBECONFIG_PATH", str(tmp_path / "absent"))

    def test_no_snapshot_is_captured_from_an_unreachable_cluster(self, monkeypatch):
        probe = _load("opsmembench_live_probe")
        _answer(monkeypatch, 1, "", "The connection to the server was refused")
        with pytest.raises(RuntimeError, match="connection to the server was refused"):
            probe.capture_snapshot()

    def test_a_snapshot_is_captured_when_kubectl_answers(self, monkeypatch):
        probe = _load("opsmembench_live_probe")
        _answer(monkeypatch, 0, '{"items": []}')
        assert set(probe.capture_snapshot()) == {"pods", "events", "deployments"}

    def test_a_kubectl_error_is_not_measured_as_output(self, monkeypatch):
        probe = _load("aci_token_ab")
        _answer(monkeypatch, 1, "", "The connection to the server was refused")
        with pytest.raises(RuntimeError, match="connection to the server was refused"):
            probe._raw("kubectl get pods -n demo")

    def test_an_empty_listing_is_still_reported_by_its_message(self, monkeypatch):
        probe = _load("aci_token_ab")
        _answer(monkeypatch, 0, "", "No resources found in demo namespace.")
        assert probe._raw("kubectl get pods -n demo") == "No resources found in demo namespace."
