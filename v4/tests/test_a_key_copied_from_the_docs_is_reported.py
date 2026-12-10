"""An API key that anyone can read in our own files is not a key.

Two ways one got into a running server. The install docs wrote `$(openssl rand -hex 10)` inside
`.env`, which is not a shell script, so the text itself became the key. And Docker Compose reads
`NAME=    # comment` as the value `# comment`, so the example file's own hints became the admin,
operator, read-only and dashboard keys. Existing installs still have them: say so at startup.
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


@pytest.mark.parametrize(
    "page",
    [".env.example", "README.md",
     *sorted(str(p.relative_to(_V4)) for p in (_V4 / "docs").rglob("*.md"))],
)
def test_no_env_line_we_publish_becomes_a_value_by_itself(page: str) -> None:
    text = (_V4 / page).read_text(encoding="utf-8")

    # `$(...)` is not run in .env, and Compose reads `NAME=   # hint` as the value `# hint`.
    assert re.findall(r"^[ \t]*[A-Z][A-Z0-9_]*=(?:\S*\$\(|[ \t]+#).*$", text, re.MULTILINE) == []
