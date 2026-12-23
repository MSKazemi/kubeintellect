"""An API key that anyone can read in our own files is not a key.

Ways one got into a running server. The install docs wrote `$(openssl rand -hex 10)` inside
`.env`, which is not a shell script, so the text itself became the key. Docker Compose reads
`NAME=    # comment` as the value `# comment`, so the example file's own hints became the admin,
operator, read-only and dashboard keys. And our pages showed `<...>` placeholders and example
keys that work when copied. Existing installs still have them: say so at startup.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app import main
from app.core import config_audit
from app.core.config import settings
from app.core.public_keys import is_public_api_key

_V4 = Path(__file__).resolve().parents[1]
_SETTINGS = (
    "KUBEINTELLECT_SUPERADMIN_KEYS",
    "KUBEINTELLECT_ADMIN_KEYS",
    "KUBEINTELLECT_OPERATOR_KEYS",
    "KUBEINTELLECT_READONLY_KEYS",
    "KUBEINTELLECT_DASHBOARD_KEYS",
    "DEMO_KEY_HMAC_SECRET",
)
_PUBLIC = ("ki-admin-$(openssl rand -hex 10)", "# e.g. ki-admin-a1b2c3d4e5f6...")


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    for name in _SETTINGS:
        monkeypatch.setattr(settings, name, "")
    logger = MagicMock()
    monkeypatch.setattr("app.utils.logger.get_logger", lambda _: logger)
    return logger


@pytest.mark.parametrize("value", _PUBLIC)
@pytest.mark.parametrize("name", _SETTINGS)
def test_a_public_key_is_reported_by_setting_and_never_printed(
    name: str, value: str, log: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, name, value)

    config_audit.log_public_api_keys()

    (message,), _ = log.error.call_args
    assert name in message and "Rotate" in message
    assert value not in message
    assert log.error.call_count == 1


@pytest.mark.parametrize("value", (
    "ki-admin-<run: openssl rand -hex 10>",
    "<pick-a-strong-token>",
    "ki-admin-<your-key>",
    "<a long random string>",
    "<the key>",
    "<random>",
    "ki-admin-...",
    "ki-op-...",
    "ki-ro-...",
    "ki-dash-...",
    "ki-admin-a1b2c3d4e5f6...",
    "ki-admin-xxx",
    "ki-admin-xxxxxxxxxxxxxxxx",
    "ki-admin-a1b2c3d4e5",
    "ki-su-rootkey",
    "ki-admin-abc123",
    "ki-admin-def456",
    "ki-op-def456",
    "ki-op-xyz789",
    "ki-ro-xyz789",
    "ki-ro-qwerty",
    "ki-ro-dev",
    "ki-dash-asdfgh",
    "ki-admin-old",
    "ki-admin-new",
    "ki-admin-OLD",
    "ki-admin-NEW",
))
def test_a_key_we_published_is_public(value: str) -> None:
    assert is_public_api_key(value)


@pytest.mark.parametrize("value", (
    "ki-admin-9b73a00cc243d6730590",
    "4f1c0a9e7d2b8c6a5e3f1a0b9c8d7e6f5a4b3c2d",
    "q7Zk+9/AbCdEf0123456789==",
    "Xb3_k-9QpL2mN8vR4tY6wZ1aC5eG7hJ0",
    # A password manager may use these symbols.
    "p<9$a>#z...Q",
    "a<b",
    # Longer than a published example, so not that key.
    "ki-admin-abc1234",
    "ki-admin-newton",
))
def test_a_generated_key_is_not_public(value: str) -> None:
    assert not is_public_api_key(value)


def test_one_public_key_in_a_list_is_enough(
    log: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "KUBEINTELLECT_ADMIN_KEYS", "ki-admin-0f3a9c,ki-admin-abc123")

    config_audit.log_public_api_keys()

    (message,), _ = log.error.call_args
    assert "KUBEINTELLECT_ADMIN_KEYS" in message
    assert "ki-admin-abc123" not in message and "ki-admin-0f3a9c" not in message


def test_a_generated_key_is_not_reported(log: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "KUBEINTELLECT_ADMIN_KEYS", "ki-admin-0f3a9c,ki-admin-77b1")

    config_audit.log_public_api_keys()

    log.error.assert_not_called()


def test_the_server_reports_it_while_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    called = MagicMock()
    monkeypatch.setattr(config_audit, "log_public_api_keys", called)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "CORTEX_V4_ENABLED", True)
    monkeypatch.setattr(settings, "REQUIRE_AUTH", False)
    # Stop startup at the first step after the configuration checks.
    monkeypatch.setattr("app.agent.workflow.init_graph", MagicMock(side_effect=RuntimeError("stop")))

    async def start() -> None:
        async with main.lifespan(main.app):
            pass

    with pytest.raises(SystemExit):
        asyncio.run(start())

    called.assert_called_once_with()


_PAGES = [
    ".env.example",
    "README.md",
    *sorted(str(p.relative_to(_V4)) for p in (_V4 / "docs").rglob("*.md")),
    "deploy/helm/kubeintellect/README.md",
    *sorted(str(p.relative_to(_V4)) for p in (_V4 / "deploy/helm/kubeintellect").glob("values*.y*ml*")),
]


@pytest.mark.parametrize("page", _PAGES)
def test_no_env_line_we_publish_becomes_a_value_by_itself(page: str) -> None:
    text = (_V4 / page).read_text(encoding="utf-8")

    # `$(...)` is not run in .env, and Compose reads `NAME=   # hint` as the value `# hint`.
    assert re.findall(r"^[ \t]*[A-Z][A-Z0-9_]*=(?:\S*\$\(|[ \t]+#).*$", text, re.MULTILINE) == []


@pytest.mark.parametrize("page", _PAGES)
def test_no_line_we_publish_sets_a_key_by_being_copied(page: str) -> None:
    text = (_V4 / page).read_text(encoding="utf-8")

    # In `.env` a key line has no value: any text there, example or placeholder, is a key.
    env_lines = re.findall(
        r"^[ \t]*(?:KUBEINTELLECT_[A-Z]+_KEYS|DEMO_KEY_HMAC_SECRET)=[ \t]*\S.*$",
        text, re.MULTILINE,
    )
    # In a shell command the value has to come from the shell.
    commands = [
        value
        for value in re.findall(r"(?:set KUBEINTELLECT_[A-Z]+_KEYS|ApiKeys)=(\S*)", text)
        if value.strip("\"'") and "$" not in value
    ]
    # In Helm values it is left empty.
    yaml_values = [
        value
        for value in re.findall(r"^[ \t]*[A-Za-z]+ApiKeys:([^#\n]*)", text, re.MULTILINE)
        if value.strip() not in ("", '""')
    ]

    assert (env_lines, commands, yaml_values) == ([], [], [])


def test_a_copied_example_env_file_refuses_to_run_without_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # With no key every caller is `admin`, and Compose publishes the port on every interface.
    for name in ("REQUIRE_AUTH", "DEMO_KEY_HMAC_SECRET", "KUBEINTELLECT_SUPERADMIN_KEYS",
                 "KUBEINTELLECT_ADMIN_KEYS", "KUBEINTELLECT_OPERATOR_KEYS",
                 "KUBEINTELLECT_READONLY_KEYS", "KUBEINTELLECT_DASHBOARD_KEYS"):
        monkeypatch.delenv(name, raising=False)

    copied = type(settings)(_env_file=_V4 / ".env.example")

    assert not copied.auth_enabled
    assert copied.REQUIRE_AUTH
