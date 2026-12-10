"""The Compose stack must not publish a port on every interface by default.

It runs an API that holds a kubeconfig, Postgres with a default password and Grafana with
anonymous Admin. A published port with no host address listens on all of them, so anyone who
could reach the machine could reach those. `KI_BIND_ADDRESS` is the opt-in for another address.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.yaml"
_VARIABLE = re.compile(r"\$\{(\w+)(?::?-([^}]*))?\}")


def _published(environment: dict[str, str]) -> dict[str, str]:
    """Map `service container-port` to the host address it is published on ("" is all)."""
    services = yaml.safe_load(_COMPOSE.read_text(encoding="utf-8"))["services"]
    found: dict[str, str] = {}

    def resolve(text: str) -> str:
        return _VARIABLE.sub(lambda m: environment.get(m[1]) or m[2] or "", text)

    for name, service in services.items():
        # Host networking publishes every listening port and ignores `ports`.
        assert service.get("network_mode") != "host", f"{name} uses host networking"
        for port in service.get("ports", []):
            if isinstance(port, dict):
                found[f"{name} {port['target']}"] = resolve(port.get("host_ip", ""))
                continue
            # [host-address:][host-port:]container-port
            parts = resolve(str(port)).rsplit(":", 2)
            found[f"{name} {parts[-1]}"] = parts[0] if len(parts) == 3 else ""
    return found


def test_every_published_port_is_loopback_by_default() -> None:
    published = _published({})

    assert {"kubeintellect 8000", "postgres 5432", "grafana 3000"} <= set(published)
    exposed = {port: host for port, host in published.items() if host != "127.0.0.1"}
    assert exposed == {}


@pytest.mark.parametrize("address", ["0.0.0.0", "192.0.2.10"])
def test_one_variable_moves_every_published_port(address: str) -> None:
    published = _published({"KI_BIND_ADDRESS": address})

    assert set(published.values()) == {address}
