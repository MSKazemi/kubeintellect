"""`run_helm` accepts only what inspecting a release needs.

Each refusal below also asserts that nothing was executed; the accepted forms are the vacuity guard.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from app.tools import helm_tool as ht


def _run(command: str, stdout: str = "") -> tuple[str, list[tuple[list[str], dict]]]:
    seen: list[tuple[list[str], dict]] = []

    def fake_run(argv, *args, **kwargs):
        seen.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    with mock.patch.object(ht.subprocess, "run", fake_run):
        out = ht.run_helm.invoke({"command": command})
    return out, seen


@pytest.mark.parametrize("command", [
    "helm show values /etc/passwd",
    "helm show values ./chart",
    "helm show values ../chart",
    "helm show chart chart.tgz",
    "helm show chart a/b/c",
    "helm show chart https://example.invalid/c.tgz",
    "helm show chart oci://example.invalid/c",
    "helm show chart file:///tmp/c",
    "helm show values -- /etc/passwd",
    "helm show chart nginx --repo https://example.invalid",
    "helm show chart nginx --repo=https://example.invalid",
    "helm --repo https://example.invalid show chart bitnami/nginx",
    "helm show chart bitnami/nginx --repository-cache /tmp/x",
    "helm show chart bitnami/nginx --verify --keyring /etc/passwd",
    "helm show chart bitnami/nginx --ca-file=/etc/passwd",
    "helm show chart",
    "helm show chart bitnami/nginx /etc/passwd",
    "helm search hub nginx",
    "helm search hub nginx --endpoint https://example.invalid",
    "helm search --regexp repo hub nginx",
    "helm search --fail-on-no-result repo hub nginx",
    "helm get all shop --template x",
    "helm get all shop --template={{.Release.Manifest}}",
    "helm status shop --debug",
    "helm --debug status shop",
    "helm status shop --show-resources",
    "helm status shop -o json",
    "helm status shop -ojson",
    "helm status shop -o=yaml",
    "helm status shop --output=json",
    "helm -o json status shop",
    "helm list -q -A",
    "helm list -Aq",
    "helm list --short -A",
    "helm list -A --no-headers",
    "helm env --debug",
    "helm version --template x",
    "helm -A list",
    "helmfile list",
    "helm-plugin list",
])
def test_refused_and_nothing_runs(command):
    out, seen = _run(command)
    assert out.startswith(("[Not Allowed]", "[Protected]")), out
    assert not seen


def test_a_chart_reference_that_is_a_local_path_is_refused(tmp_path, monkeypatch):
    (tmp_path / "repo" / "chart").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    out, seen = _run("helm show values repo/chart")
    assert out.startswith("[Not Allowed]") and not seen


@pytest.mark.parametrize("command", [
    "helm list -An monitoring",
    "helm list -n=kube-system",
    "helm list -n prod --namespace=kube-system",
])
def test_a_protected_namespace_in_any_spelling_is_refused(command):
    out, seen = _run(command)
    assert out.startswith("[Protected]") and not seen


@pytest.mark.parametrize("command", [
    "helm show chart bitnami/nginx",
    "helm show values bitnami/nginx --version 15.0.0",
    "helm show readme bitnami/nginx --devel",
    "helm show values bitnami/nginx --jsonpath={.image}",
    "helm search repo nginx",
    "helm search repo nginx -l -o json",
    "helm search repo -r ngin.* --version=1.0.0",
    "helm list -Aa --filter=shop -o=json",
    "helm list -nprod --deployed -m 5",
    "helm status shop -n prod -o table --revision 2",
    "helm history shop --max=5 -o yaml",
    "helm get values shop -a -ojson",
    "helm get manifest shop --revision=1",
    "helm -n prod get metadata shop",
    "helm version --short",
    "helm env HELM_CACHE_HOME",
])
def test_inspection_commands_still_run(command):
    out, seen = _run(command)
    assert len(seen) == 1, out


@pytest.mark.parametrize("command", ["helm env", "helm env HELM_KUBETOKEN"])
def test_helm_env_runs_without_the_connection_variables(monkeypatch, command):
    monkeypatch.setenv("HELM_KUBETOKEN", "not-a-real-token")
    monkeypatch.setenv("HELM_KUBEAPISERVER", "https://example.invalid")
    monkeypatch.setenv("HELM_NAMESPACE", "shop")
    out, seen = _run(command)
    env = seen[0][1]["env"]
    assert not [k for k in env if k.startswith("HELM_KUBE")]
    assert env["HELM_NAMESPACE"] == "shop"
    assert "withheld" in out


def test_status_output_has_protected_kinds_removed():
    manifest = "STATUS: deployed\nMANIFEST:\n---\nkind: Secret\ndata:\n  p: aGk=\n"
    out, _ = _run("helm status shop", stdout=manifest)
    assert "aGk=" not in out
    assert "deployed" in out
