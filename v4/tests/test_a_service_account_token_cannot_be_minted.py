"""ServiceAccount tokens are shielded; `create token` is a way to obtain one."""
from __future__ import annotations

import pytest

from app.tools import kubectl_tool as kt


@pytest.fixture
def ran(monkeypatch):
    """Capture the argv that would reach kubectl; empty means nothing ran."""
    seen: dict = {}

    class _Proc:
        returncode = 0
        stdout = "eyJhbGciOiJSUzI1NiJ9.token\n"
        stderr = ""

    def _fake(argv, **kwargs):
        seen["argv"] = argv
        return _Proc()

    monkeypatch.setattr(kt.subprocess, "run", _fake)
    return seen


@pytest.mark.parametrize("role", ["operator", "admin", "superadmin"])
@pytest.mark.parametrize(
    "command",
    [
        "kubectl create token deployer -n shop",
        "kubectl create -n shop token deployer",
        "kubectl create --duration 1h token deployer -n shop",
    ],
)
def test_no_role_can_mint_a_token_even_auto_approved(ran, role, command):
    out = kt.run_kubectl.func(command, config={"configurable": {"user_role": role, "hitl_bypass": True}})
    assert "argv" not in ran
    assert out.startswith("[Protected]") and "serviceaccounts/token" in out


def test_creating_something_else_is_not_caught():
    args = ["kubectl", "create", "configmap", "cfg", "--from-literal=k=token", "-n", "shop"]
    assert kt._blocked_resource_hit("create", args) is None
