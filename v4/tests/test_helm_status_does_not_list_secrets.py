"""Helm 4's `status` always lists the release's resources, Secrets included.

Helm 3 printed that section only with `--show-resources`, which `run_helm` never accepted. Helm 4
prints it every time, so a plain `helm status` started naming the release's Secrets, their type and
their key count: what `run_kubectl` refuses for every role.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.tools.helm_tool import run_helm

# The layout `helm status` 4.3.3 printed for a real release on k3s, 2026-12-24.
_STATUS = """NAME: canary
LAST DEPLOYED: Thu Dec 24 02:28:46 2026
NAMESPACE: demo
STATUS: deployed
REVISION: 1
DESCRIPTION: Install complete
RESOURCES:
==> v1/Secret
NAME            TYPE     DATA   AGE
canary-secret   Opaque   1      54s
canary-listed   Opaque   1     54s

==> v1/ServiceAccount
NAME          SECRETS   AGE
canary-runner 0         54s

==> v1/ConfigMap
NAME            DATA   AGE
canary-config   1      54s

==> v1/Secret(related)
NAME             TYPE     DATA   AGE
canary-related   Opaque   2      54s


TEST SUITE: None
NOTES:
Installed canary.
"""


def _status(stdout: str) -> str:
    proc = MagicMock(stdout=stdout, stderr="", returncode=0)
    with patch("subprocess.run", return_value=proc):
        return run_helm.invoke({"command": "helm status canary -n demo"})


def test_status_does_not_name_secrets_or_service_accounts() -> None:
    result = _status(_STATUS)
    for name in ("canary-secret", "canary-listed", "canary-related", "canary-runner", "Opaque"):
        assert name not in result


def test_status_keeps_the_rest_and_says_what_it_removed() -> None:
    result = _status(_STATUS)
    for kept in ("STATUS: deployed", "RESOURCES:", "==> v1/ConfigMap", "canary-config",
                 "TEST SUITE: None", "Installed canary."):
        assert kept in result
    assert "3 protected resource listing(s) were removed" in result


def test_status_without_a_resource_section_is_unchanged() -> None:
    plain = "NAME: canary\nSTATUS: deployed\nNOTES:\n==> v1/Secret is how the chart stores it.\n"
    assert _status(plain) == plain.strip()
