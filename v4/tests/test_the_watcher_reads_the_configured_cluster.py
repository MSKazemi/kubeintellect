"""The sensorium watches the cluster the tools act on: the one `KUBECONFIG_PATH` names.

Its `kubectl get --watch` was started with the plain process environment, while every tool sets
`KUBECONFIG` from `KUBECONFIG_PATH`. With only that setting, the watcher followed whatever cluster
kubectl picked by itself, under the other cluster's id.
"""

import asyncio
import os
import sys
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.sensorium import k8s_watcher

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake kubectl is a shell script")


async def _kubeconfig_the_watch_ran_with(tmp_path, configured: str, inherited: str) -> str:
    """Run the real watch loop against a `kubectl` that reports the KUBECONFIG it was given."""
    fake = tmp_path / "kubectl"
    fake.write_text('#!/bin/sh\nprintf \'{"kubeconfig":"%s"}\\n\' "$KUBECONFIG"\n', encoding="utf-8")
    fake.chmod(0o755)

    seen: asyncio.Queue = asyncio.Queue()
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "KUBECONFIG": inherited}
    with patch.dict(os.environ, env), patch.object(settings, "KUBECONFIG_PATH", configured):
        task = asyncio.create_task(k8s_watcher._watch_loop(
            ["get", "events", "-A"], lambda doc, cluster_id: doc, "c1", seen.put_nowait,
            name=f"kubeconfig-test {configured}",
        ))
        try:
            document = await asyncio.wait_for(seen.get(), timeout=10)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            k8s_watcher._streams.pop(f"kubeconfig-test {configured}", None)
    return document["kubeconfig"]


async def test_the_configured_kubeconfig_wins_over_the_inherited_one(tmp_path):
    ran_with = await _kubeconfig_the_watch_ran_with(tmp_path, "/etc/ki/cluster-a", "/etc/ki/cluster-b")

    assert ran_with == "/etc/ki/cluster-a"


async def test_a_home_relative_path_is_expanded(tmp_path):
    ran_with = await _kubeconfig_the_watch_ran_with(tmp_path, "~/.kube/ki", "/etc/ki/cluster-b")

    assert ran_with == os.path.expanduser("~/.kube/ki")


async def test_an_empty_setting_leaves_kubectl_to_the_service_account(tmp_path):
    """The chart sets `KUBECONFIG_PATH=""`; the tools then run with an empty KUBECONFIG too."""
    ran_with = await _kubeconfig_the_watch_ran_with(tmp_path, "", "/etc/ki/cluster-b")

    assert ran_with == ""
