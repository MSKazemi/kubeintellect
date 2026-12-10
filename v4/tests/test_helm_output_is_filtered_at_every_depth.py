"""`run_helm` filters wrapped protected objects, and redacts what helm writes to stderr."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from app.tools import helm_tool
from app.tools.helm_tool import run_helm

DATA = "c3ludGhldGlj"

WRAPPED = {
    "list": (
        "apiVersion: v1\nkind: List\nitems:\n"
        f"- apiVersion: v1\n  kind: Secret\n  data:\n    p: {DATA}\n"
    ),
    "kind_first": f"kind: List\nitems:\n  - kind: Secret\n    data: {{p: {DATA}}}\n",
    "nested_list": (
        "kind: List\nitems:\n- kind: List\n  items:\n"
        f"  - kind: Secret\n    data: {{p: {DATA}}}\n"
    ),
    "typed_list_without_item_kinds": f"kind: SecretList\nitems:\n- data: {{p: {DATA}}}\n",
    "json": f'{{"apiVersion": "v1", "kind": "Secret", "data": {{"p": "{DATA}"}}}}\n',
    "flow": f"{{kind: Secret, data: {{p: {DATA}}}}}\n",
    "indented_root": f"  apiVersion: v1\n  kind: Secret\n  data:\n    p: {DATA}\n",
    "unparseable_list": f"kind: List\nitems:\n- kind: Secret\n  data: {{p: {DATA}}}\n  : : [\n",
}

ROLE_BINDING = (
    "apiVersion: rbac.authorization.k8s.io/v1\nkind: RoleBinding\nmetadata:\n  name: rb\n"
    "subjects:\n- kind: ServiceAccount\n  name: shop\n"
)


@pytest.mark.parametrize("name", sorted(WRAPPED))
def test_a_wrapped_secret_is_removed(name: str) -> None:
    manifest = f"---\nkind: ConfigMap\nmetadata:\n  name: keep-me\n---\n{WRAPPED[name]}"
    out = helm_tool._strip_blocked_kinds(manifest)
    assert DATA not in out, out
    assert "keep-me" in out, out
    assert "removed from this manifest" in out, out


def test_a_binding_that_only_names_a_service_account_is_kept() -> None:
    manifest = f"---\n{ROLE_BINDING}"
    assert helm_tool._strip_blocked_kinds(manifest) == manifest


def test_a_list_of_harmless_objects_is_kept() -> None:
    manifest = "---\nkind: List\nitems:\n- kind: ConfigMap\n  metadata:\n    name: keep-me\n"
    assert helm_tool._strip_blocked_kinds(manifest) == manifest


def test_the_heading_after_a_removed_document_survives() -> None:
    output = f"HOOKS:\nMANIFEST:\n---\n{WRAPPED['list']}\nNOTES:\nread me\n"
    out = helm_tool._strip_blocked_kinds(output)
    assert DATA not in out, out
    assert "NOTES:\nread me" in out, out


def _run(command: str, stderr: str, returncode: int) -> str:
    proc = MagicMock()
    proc.stdout, proc.stderr, proc.returncode = "", stderr, returncode
    with patch("subprocess.run", return_value=proc):
        return run_helm.invoke({"command": command})


@pytest.mark.parametrize("returncode", [0, 1])
def test_credentials_in_stderr_are_not_returned(returncode: int) -> None:
    stderr = (
        "Error: query: dial postgresql://helm:synthetic-pw@db.internal:5432/releases failed\n"
        'Error: Get "https://admin:synthetic-pw2@10.0.0.1/version": refused\n'
        "password: synthetic-pw3\n"
    )
    out = _run("helm status shop", stderr, returncode)
    for secret in ("synthetic-pw", "10.0.0.1"):
        assert secret not in out, out
    assert "dial postgresql://" in out, out


def test_a_redacted_failure_is_still_classified() -> None:
    """The cluster-unreachable notice is decided from the raw text, not the redacted copy."""
    out = _run(
        "helm status shop",
        'Error: Kubernetes cluster unreachable: Get "https://10.0.0.1/version": '
        "dial tcp 10.0.0.1:443: connect: connection refused\n",
        1,
    )
    assert "The cluster is not reachable from here." in out, out
