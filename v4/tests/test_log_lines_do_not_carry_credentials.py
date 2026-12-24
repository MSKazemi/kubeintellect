"""Server log lines that quote a command or a person's message carry no credential values."""
from __future__ import annotations

import logging

import pytest
from app.tools.helm_tool import run_helm
from app.tools.kubectl_tool import run_kubectl
from app.utils.redact import excerpt_for_log, redact_command


@pytest.mark.parametrize("command", [
    "kubectl --token synthetic-pw get pods",
    "kubectl --token=synthetic-pw get pods",
    "kubectl create secret generic s --from-literal=pw=synthetic-pw",
    "kubectl create secret generic s --from-literal pw='synthetic-pw'",
    "kubectl create secret docker-registry r --docker-password synthetic-pw",
    "kubectl set env deploy/shop DB_PASSWORD=synthetic-pw",
    """kubectl patch secret s -p '{"stringData":{"password":"synthetic-pw"}}'""",
    'kubectl exec shop -- curl -H "Authorization: Bearer synthetic-pw" http://svc',
    "kubectl exec shop -- psql postgresql://u:synthetic-pw@db/app",
])
def test_a_command_loses_the_value(command: str) -> None:
    assert "synthetic-pw" not in redact_command(command)


@pytest.mark.parametrize("command", [
    "kubectl get secrets -n kube-system",
    "kubectl get pod kubeintellect-server-6d4b9c7f8d-abcde -n shop -o jsonpath='{.data.token}'",
    "helm get values shop -n default",
])
def test_an_ordinary_command_is_unchanged(command: str) -> None:
    assert redact_command(command) == command


@pytest.mark.parametrize("message", [
    "my password is synthetic-pw",
    "note: password=synthetic-pw",
    "connect to postgresql://u:synthetic-pw@db/app",
    "x" * 70 + " token=synthetic-pw",
])
def test_a_message_excerpt_loses_the_value(message: str) -> None:
    excerpt = excerpt_for_log(message)
    assert "synthetic" not in excerpt
    assert len(excerpt) <= 80


def test_an_ordinary_message_is_still_logged() -> None:
    assert excerpt_for_log("why is shop crashlooping?") == "why is shop crashlooping?"


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.mark.parametrize("tool,command", [
    (run_kubectl, "kubectl --token synthetic-pw get pods"),
    (run_helm, "helm list --kube-token synthetic-pw"),
])
def test_a_refused_command_is_logged_without_the_token(tool, command: str) -> None:
    # The `kubeintellect` logger does not propagate, so `caplog` would see nothing.
    handler = _Collect()
    root = logging.getLogger("kubeintellect")
    root.addHandler(handler)
    try:
        tool.invoke({"command": command})
    finally:
        root.removeHandler(handler)
    logged = "\n".join(handler.lines)
    assert "<redacted>" in logged, logged
    assert "synthetic-pw" not in logged, logged
