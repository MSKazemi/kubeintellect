"""The one-shot ECS bootstrap must not open the cluster-admin kubeconfig, and its check must run.

It made `/etc/rancher/k3s/k3s.yaml` world-readable, and it probed `/healthz` with a `curl` the
image does not ship, so a healthy install was reported as failed.
"""
from __future__ import annotations

from pathlib import Path

_V4 = Path(__file__).resolve().parents[1]
_SCRIPT = _V4 / "scripts" / "alibaba_ecs_k3s_bootstrap.sh"


def _commands() -> str:
    lines = _SCRIPT.read_text(encoding="utf-8").splitlines()
    return "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))


def test_the_system_kubeconfig_is_copied_not_opened() -> None:
    commands = _commands()
    assert "chmod" not in commands
    assert 'sudo install -m 600 -o "$(id -u)" -g "$(id -g)" /etc/rancher/k3s/k3s.yaml' in commands
    assert "KUBECONFIG=/etc/rancher" not in commands


def test_the_health_check_uses_something_the_image_has() -> None:
    assert "-- curl" not in _commands().replace("\\\n", " ")
    assert "urllib.request.urlopen('http://localhost:8000/healthz'" in _commands()
    # The premise: the runtime stage installs no curl.
    runtime = (_V4 / "Dockerfile").read_text(encoding="utf-8").split("AS runtime", 1)[1]
    assert not any(
        "apt-get install" in ln and "curl" in ln for ln in runtime.splitlines()
    )
