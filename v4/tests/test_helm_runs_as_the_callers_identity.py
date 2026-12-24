"""`run_helm` runs with the kubeconfig `run_kubectl` would use for the same request.

The tool takes the run config like `run_kubectl` does. A restricted identity that cannot be issued
means nothing runs; helm is never retried as the server.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from app.core.config import settings
from app.tools import helm_tool as ht
from app.tools import session_identity as si

SERVER = "/srv/admin.conf"
READONLY = "/run/ki/readonly.kubeconfig"


def _readonly(base):
    return READONLY


def _bound(namespace, base):
    return f"/run/ki/{namespace}.kubeconfig"


def _unavailable(*args):
    raise si.IdentityUnavailable("ServiceAccount 'kubeintellect-readonly' does not exist")


def _run(
    role: str,
    *,
    bound: str | None = None,
    command: str = "helm list -n default",
    readonly=_readonly,
    bound_identity=_bound,
    readonly_enabled: bool = True,
    returncode: int = 0,
    stderr: str = "",
):
    """Invoke run_helm through the tool boundary; return the answer and the kwargs of each run."""
    seen: list[dict] = []

    def fake_run(argv, *args, **kwargs):
        seen.append(kwargs)
        return SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

    conf = {"user_role": role, "thread_id": "helm"}
    if bound:
        conf["bound_namespace"] = bound
    with (
        mock.patch.object(settings, "READONLY_IDENTITY_ENABLED", readonly_enabled),
        mock.patch.object(settings, "SESSION_IDENTITY_ENABLED", True),
        mock.patch.object(settings, "KUBECONFIG_PATH", SERVER),
        mock.patch.object(si, "readonly_kubeconfig", readonly),
        mock.patch.object(si, "kubeconfig_for", bound_identity),
        mock.patch.object(ht.subprocess, "run", fake_run),
    ):
        out = ht.run_helm.invoke({"command": command}, config={"configurable": conf})
    return out, seen


def _kubeconfigs(seen: list[dict]) -> list[str]:
    return [kwargs["env"]["KUBECONFIG"] for kwargs in seen]


# ── which identity ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    ["helm list -n default", "helm get values shop -n default", "helm history shop"],
)
def test_a_readonly_turn_runs_helm_as_the_readonly_identity(command):
    _, seen = _run("readonly", command=command)
    assert _kubeconfigs(seen) == [READONLY]


@pytest.mark.parametrize("role", ["operator", "admin", "superadmin"])
def test_other_roles_keep_the_server_identity(role):
    _, seen = _run(role)
    assert _kubeconfigs(seen) == [SERVER]


def test_a_bound_session_uses_its_namespace_identity():
    _, seen = _run("operator", bound="b3-c1")
    assert _kubeconfigs(seen) == ["/run/ki/b3-c1.kubeconfig"]


def test_with_the_readonly_identity_off_a_readonly_turn_uses_the_server_identity():
    _, seen = _run("readonly", readonly_enabled=False)
    assert _kubeconfigs(seen) == [SERVER]


@pytest.mark.parametrize(
    "role,bound,kwargs",
    [
        ("readonly", None, {"readonly": _unavailable}),
        ("operator", "b3-c1", {"bound_identity": _unavailable}),
    ],
)
def test_no_identity_means_no_helm(role, bound, kwargs):
    out, seen = _run(role, bound=bound, **kwargs)
    assert not seen and out.startswith("[Session identity unavailable]")


def test_the_run_config_is_not_part_of_the_model_facing_schema():
    assert set(ht.run_helm.tool_call_schema.model_json_schema()["properties"]) == {"command"}


# ── nothing may override a restricted kubeconfig ─────────────────────────────


_OVERRIDES = {
    "HELM_KUBEAPISERVER": "https://example.invalid",
    "HELM_KUBETOKEN": "not-a-real-token",
    "HELM_KUBECONTEXT": "other",
    "HELM_KUBEASUSER": "someone",
}


def test_helm_kube_variables_are_removed_for_a_restricted_identity(monkeypatch):
    for name, value in _OVERRIDES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HELM_NAMESPACE", "default")
    _, seen = _run("readonly")
    assert not set(_OVERRIDES) & set(seen[0]["env"])
    assert seen[0]["env"]["HELM_NAMESPACE"] == "default"


def test_helm_kube_variables_are_kept_for_the_server_identity(monkeypatch):
    for name, value in _OVERRIDES.items():
        monkeypatch.setenv(name, value)
    _, seen = _run("admin")
    assert {k: seen[0]["env"][k] for k in _OVERRIDES} == _OVERRIDES


def test_the_sql_release_driver_is_refused_for_a_restricted_identity(monkeypatch):
    monkeypatch.setenv("HELM_DRIVER", "SQL")
    out, seen = _run("readonly")
    assert not seen and out.startswith("[Session identity unavailable]")
    _, seen = _run("admin")
    assert len(seen) == 1


# ── what a refusal from the API server says ──────────────────────────────────

_FORBIDDEN = 'Error: list: failed to list: secrets is forbidden: User "x" cannot list'


def test_forbidden_under_a_restricted_identity_is_not_reported_as_no_releases():
    out, _ = _run("readonly", returncode=1, stderr=_FORBIDDEN)
    assert out.startswith("[helm exited 1]")
    assert "says nothing about which releases exist" in out


def test_forbidden_under_the_server_identity_gets_no_identity_note():
    out, _ = _run("admin", returncode=1, stderr=_FORBIDDEN)
    assert "restricted Kubernetes identity" not in out


@pytest.mark.parametrize(
    "role,bound,key", [("readonly", None, si.READONLY_KEY), ("operator", "b3-c1", "b3-c1")]
)
def test_an_unauthorized_token_is_forgotten(role, bound, key):
    with mock.patch.object(si, "forget") as forget:
        _run(role, bound=bound, returncode=1, stderr="Error: Unauthorized")
    forget.assert_called_once_with(key)


def test_the_server_identity_has_no_token_to_forget():
    with mock.patch.object(si, "forget") as forget:
        _run("admin", returncode=1, stderr="Error: Unauthorized")
    forget.assert_not_called()
