"""A Namespace sent on stdin is guarded like the same namespace named on the command line."""
from __future__ import annotations

import pytest

from app.tools import kubectl_tool as kt


def _namespace(name: str) -> str:
    return f"apiVersion: v1\nkind: Namespace\nmetadata:\n  name: {name}\n"


@pytest.mark.parametrize("verb", ["apply", "delete", "replace"])
def test_a_blocked_namespace_manifest_is_refused(verb):
    refusal = kt._check_protected_access(verb, ["kubectl", verb, "-f", "-"], _namespace("kube-system"))
    assert refusal and "kube-system" in refusal


def test_it_is_refused_inside_a_list_too():
    stdin = "kind: List\nitems:\n- kind: Namespace\n  metadata:\n    name: monitoring\n"
    assert kt._check_protected_access("delete", ["kubectl", "delete", "-f", "-"], stdin)


@pytest.mark.parametrize(
    "stdin",
    [
        _namespace("shop"),
        "kind: PersistentVolume\nmetadata:\n  name: data\n",
        "kind: CustomResourceDefinition\nmetadata:\n  name: widgets.example.com\n",
    ],
)
def test_a_cascading_manifest_delete_asks_even_when_auto_approved(stdin):
    assert kt._requires_always_confirm("delete", ["kubectl", "delete", "-f", "-"], stdin)
    assert kt._requires_always_confirm("replace", ["kubectl", "replace", "--force", "-f", "-"], stdin)


def test_a_configmap_manifest_delete_is_not_always_confirm():
    stdin = "kind: ConfigMap\nmetadata:\n  name: cm\n  namespace: shop\n"
    assert not kt._requires_always_confirm("delete", ["kubectl", "delete", "-f", "-"], stdin)


def test_the_namespace_object_does_not_count_as_staying_inside_a_bound_namespace():
    args = ["kubectl", "apply", "-f", "-"]
    assert not kt._stays_within_namespace("apply", args, _namespace("shop"), "shop")
