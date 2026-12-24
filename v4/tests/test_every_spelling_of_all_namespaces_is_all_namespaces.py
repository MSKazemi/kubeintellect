"""`-wA`, `-A=true` and `--all=1` mean what `-A` and `--all` mean."""
from __future__ import annotations

import shlex

import pytest

from app.tools import kubectl_tool as kt


@pytest.mark.parametrize("flag", ["-A=true", "-wA", "-RA", "-Aowide", "-RAojson"])
def test_a_grouped_or_valued_spelling_is_all_namespaces(flag):
    assert kt._is_all_namespaces(["kubectl", "get", "pods", flag])


@pytest.mark.parametrize("flag", ["-A=false", "-lapp=A", "-nA", "-LApp", "-cA"])
def test_an_a_that_is_false_or_part_of_a_value_is_not(flag):
    assert not kt._is_all_namespaces(["kubectl", "get", "pods", flag])


@pytest.mark.parametrize(
    "command",
    ["kubectl delete pods -RA --all", "kubectl label pods -A=true a=b --all"],
)
def test_a_cluster_wide_write_is_refused_in_any_spelling(command):
    args = shlex.split(command)
    refusal = kt._check_protected_access(args[1], args)
    assert refusal and "cluster-wide mutation" in refusal


@pytest.mark.parametrize("flag", ["--all=1", "--all=t", "--all=T", "--all=TRUE"])
def test_every_true_value_of_all_asks_for_confirmation(flag):
    args = ["kubectl", "delete", "pods", flag, "-n", "shop"]
    assert kt._requires_always_confirm("delete", args)
