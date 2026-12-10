"""A qualified, listed or later-operand type word is the same resource type."""
from __future__ import annotations

import shlex

import pytest

from app.tools import kubectl_tool as kt


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get namespaces.v1./kube-system -o yaml",
        "kubectl delete namespaces.v1. kube-system",
        "kubectl delete ns,pods kube-system",
        "kubectl delete pod/web ns/kube-system -n shop",
        "kubectl label namespaces.v1./kube-system a=b",
    ],
)
def test_a_blocked_namespace_object_is_refused(command):
    args = shlex.split(command)
    refusal = kt._check_protected_access(args[1], args)
    assert refusal and "kube-system" in refusal


@pytest.mark.parametrize(
    "command",
    [
        "kubectl delete namespaces.v1. shop",
        "kubectl delete ns,pods shop",
        "kubectl delete pod/web ns/shop",
        "kubectl delete crds widgets.example.com",
        "kubectl delete customresourcedefinitions.apiextensions.k8s.io widgets.example.com",
        "kubectl delete persistentvolumes.v1. data",
    ],
)
def test_a_cascading_delete_asks_in_every_spelling(command):
    assert kt._requires_always_confirm("delete", shlex.split(command))


@pytest.mark.parametrize(
    "command",
    ["kubectl delete pod web -n shop", "kubectl delete pvc data -n shop", "kubectl delete deploy/api -n shop"],
)
def test_a_named_namespaced_delete_still_honours_auto_approve(command):
    assert not kt._requires_always_confirm("delete", shlex.split(command))


def test_a_qualified_namespace_listing_is_filtered():
    args = ["kubectl", "get", "namespaces.v1."]
    out = kt._filter_namespace_output("get", args, "NAME          STATUS\nkube-system   Active\nshop   Active\n")
    assert "kube-system" not in out and "shop" in out
