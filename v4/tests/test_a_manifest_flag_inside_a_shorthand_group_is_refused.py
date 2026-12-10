"""`-Rf x` names a manifest source exactly as `-f x` does."""
from __future__ import annotations

import pytest

from app.tools import kubectl_tool as kt


@pytest.fixture
def ran(monkeypatch):
    """Capture the argv that would reach kubectl; empty means nothing ran."""
    seen: dict = {}

    class _Proc:
        returncode = 0
        stdout = "NAME   READY\napi-0  1/1\n"
        stderr = ""

    def _fake(argv, **kwargs):
        seen["argv"] = argv
        return _Proc()

    monkeypatch.setattr(kt.subprocess, "run", _fake)
    return seen


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get -Rf /srv/manifests",
        "kubectl get -Rf/srv/manifests",
        "kubectl get -Rf=/srv/manifests",
        "kubectl apply -Rf http://manifests.invalid/x.yaml",
        "kubectl diff -Rk /srv/overlay",
    ],
)
def test_a_grouped_manifest_flag_never_reaches_kubectl(ran, command):
    out = kt.run_kubectl.func(command)
    assert "argv" not in ran
    assert out.startswith("[Unsupported] Reading a manifest from")


@pytest.mark.parametrize(
    "args",
    [
        ["kubectl", "apply", "-Rf", "-"],
        ["kubectl", "logs", "-f", "api-0"],
        ["kubectl", "exec", "api-0", "--", "tar", "-xzf", "a.tgz"],
        ["kubectl", "set", "env", "deploy/api", "-eKafka=broker"],
    ],
)
def test_stdin_follow_and_container_commands_are_not_manifest_files(args):
    assert kt._external_manifest_source(args[1], args) is None
