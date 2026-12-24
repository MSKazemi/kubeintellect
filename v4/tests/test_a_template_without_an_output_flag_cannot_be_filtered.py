"""`--template` renders a caller-chosen shape even when `-o` is absent."""
from __future__ import annotations

import pytest

from app.tools import kubectl_tool as kt

LEAK = "coredns-1:kube-system\n"


@pytest.mark.parametrize("flag", ["--template={{.items}}", "--template"])
def test_a_cluster_wide_listing_with_a_template_is_withheld(flag):
    args = ["kubectl", "get", "pods", "-A", flag]
    out = kt._filter_all_namespaces_output("get", args, LEAK)
    assert out.startswith("[Protected]") and "coredns" not in out


def test_a_namespace_listing_with_a_template_is_withheld():
    args = ["kubectl", "get", "namespaces", "--template={{.items}}"]
    out = kt._filter_namespace_output("get", args, "kube-system,shop,")
    assert out.startswith("[Protected]") and "kube-system" not in out


def test_a_kind_prefixed_row_is_still_the_blocked_namespace():
    args = ["kubectl", "get", "namespaces", "--show-kind"]
    table = "NAME                    STATUS\nnamespace/kube-system   Active\nnamespace/shop          Active\n"
    out = kt._filter_namespace_output("get", args, table)
    assert "namespace/kube-system" not in out
    assert "namespace/shop" in out and "withheld" in out
