"""`config.watchtowerEnabled=false` has to switch the watchtower off.

The configmap rendered it with `| default true`, and Helm's `default` treats `false` as empty,
so the master switch for autonomous investigations could not be turned off from the chart: the
operator set `false`, the pod received `WATCHTOWER_ENABLED: "true"`.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect"


def _watchtower_env(*sets: str) -> str:
    helm = shutil.which("helm")
    if helm is None:
        pytest.skip("helm is not installed")
    command = [helm, "template", "ki", str(CHART), "--show-only", "templates/configmap.yaml"]
    for item in sets:
        command += ["--set", item]
    out = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    (value,) = [
        d["data"]["WATCHTOWER_ENABLED"]
        for d in yaml.safe_load_all(out)
        if d and "WATCHTOWER_ENABLED" in d.get("data", {})
    ]
    return value


@pytest.mark.parametrize(
    ("sets", "expected"),
    [
        (("config.watchtowerEnabled=false",), "false"),
        (("config.watchtowerEnabled=true",), "true"),
        ((), "true"),
        # `helm upgrade --reuse-values` from a release that never had the key
        (("config.watchtowerEnabled=null",), "true"),
    ],
    ids=["off", "on", "chart-default", "key-absent"],
)
def test_the_watchtower_switch_reaches_the_pod(sets, expected):
    assert _watchtower_env(*sets) == expected
