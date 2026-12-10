"""`-s` is a connection flag in every spelling pflag accepts, not only as a separate token."""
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
        "kubectl get pods -n shop -shttp://api.invalid:8080",
        "kubectl get pods -n shop -Ashttp://api.invalid:8080",
        "kubectl get pods -n shop -ws http://api.invalid:8080",
        "kubectl logs api-0 -n shop -fshttp://api.invalid",
        "kubectl -shttp://api.invalid get pods -n shop",
    ],
)
def test_an_attached_or_grouped_server_flag_never_reaches_kubectl(ran, command):
    out = kt.run_kubectl.func(command)
    assert "argv" not in ran
    assert out.startswith("[Protected] '-s'")


def test_it_does_not_ride_along_with_the_sandbox_identity():
    sandbox = "--as=system:serviceaccount:prod:read-only"
    assert not kt._identity_is_authorised(
        ["kubectl", "get", "pods", sandbox, "-shttp://api.invalid"], sandbox
    )


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods -nsandbox",
        "kubectl get pods -n shop -lapp=search",
        "kubectl exec api-0 -n shop -- du -sh",
    ],
)
def test_an_s_that_is_part_of_a_value_or_a_container_command_is_not_the_flag(command):
    assert kt._connection_flag_in(command.split()) is None
