"""Where Langfuse traces are sent.

The SDK resolves its server as `LANGFUSE_BASE_URL`, then `LANGFUSE_HOST` (deprecated since
the 5.x SDK), then **Langfuse Cloud**. Our setting is still called `LANGFUSE_HOST`, so the bridge
has to hand the SDK the current name without ever letting an empty setting fall through to the
cloud default, and `kubeintellect status` has to probe the server that actually receives traces.
"""
from __future__ import annotations

import os

import pytest

from app.core import llm

_HOST = "http://langfuse.internal:3000"
_OTHER = "http://operator-override:3000"


@pytest.fixture
def bridge(monkeypatch):
    """Run `get_langfuse_callbacks` against a private copy of the environment."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANGFUSE_", "OTEL_"))}
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.setattr(llm.settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(llm.settings, "LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setattr(llm.settings, "LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setattr(llm, "_resolve_langfuse", lambda: object)

    def run(host: str) -> dict:
        monkeypatch.setattr(llm.settings, "LANGFUSE_HOST", host)
        assert len(llm.get_langfuse_callbacks()) == 1
        return env

    run.env = env
    return run


def test_the_configured_host_reaches_the_sdk_under_its_current_name(bridge):
    assert bridge(_HOST)["LANGFUSE_BASE_URL"] == _HOST


def test_the_deprecated_name_is_still_set_for_older_sdks(bridge):
    assert bridge(_HOST)["LANGFUSE_HOST"] == _HOST


def test_an_operators_own_base_url_is_not_overwritten(bridge):
    bridge.env["LANGFUSE_BASE_URL"] = _OTHER
    assert bridge(_HOST)["LANGFUSE_BASE_URL"] == _OTHER


def test_an_empty_host_never_falls_through_to_the_cloud_default(bridge):
    env = bridge("")
    # Present-but-empty is what stops the SDK's `.get(LANGFUSE_HOST, <cloud>)` default.
    assert env["LANGFUSE_HOST"] == ""
    assert not env.get("LANGFUSE_BASE_URL")


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"LANGFUSE_HOST": _HOST}, _HOST),
        ({"LANGFUSE_BASE_URL": _OTHER}, _OTHER),
        ({"LANGFUSE_HOST": _HOST, "LANGFUSE_BASE_URL": _OTHER}, _OTHER),
        ({"LANGFUSE_HOST": _HOST, "LANGFUSE_BASE_URL": ""}, _HOST),
        ({}, ""),
    ],
)
def test_status_reports_the_server_the_sdk_would_use(monkeypatch, env, expected):
    from app import cli

    monkeypatch.setattr(os, "environ", dict(env))
    assert cli._langfuse_url() == expected
