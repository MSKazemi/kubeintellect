"""``0`` is a disruption budget, not an unset one.

``maxUnavailable: 0`` asks for no voluntary eviction at all. The template used ``| default 1``,
and Helm's ``default`` treats ``0`` as empty, so one pod could still be evicted. ``minAvailable: 0``
was skipped the same way, by a bare ``if``.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _budget(*flags: str) -> dict:
    args = ["helm", "template", "ki", str(CHART), "--show-only", "templates/poddisruptionbudget.yaml",
            "--set", "replicaCount=2", "--set", "secrets.adminApiKeys=a",
            "--set", "secrets.openaiApiKey=x", "--set", "postgres.password=p"]
    for flag in flags:
        args += ["--set", flag]
    out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    spec = yaml.safe_load(out)["spec"]
    return {key: value for key, value in spec.items() if key != "selector"}


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ((), {"maxUnavailable": 1}),
        (("podDisruptionBudget.maxUnavailable=0",), {"maxUnavailable": 0}),
        (("podDisruptionBudget.minAvailable=0",), {"minAvailable": 0}),
        (("podDisruptionBudget.minAvailable=1",), {"minAvailable": 1}),
        (("podDisruptionBudget.maxUnavailable=50%",), {"maxUnavailable": "50%"}),
        (("podDisruptionBudget.maxUnavailable=null",), {"maxUnavailable": 1}),
        (("podDisruptionBudget.minAvailable=",), {"maxUnavailable": 1}),
    ],
    ids=["default", "max-zero", "min-zero", "min-one", "max-percent", "max-absent", "min-empty"],
)
def test_the_rendered_budget_is_the_one_asked_for(flags, expected):
    assert _budget(*flags) == expected
