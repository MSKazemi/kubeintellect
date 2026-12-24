"""OpenAI shuts down `gpt-4o` and `gpt-4o-mini` on 2027-01-14.

No default this project ships may name a model with an announced shutdown date: a new install
would stop answering on that day with nothing changed on its side.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from app.core.config import _RETIRING_OPENAI_MODELS, Settings

V4 = Path(__file__).resolve().parents[1]

#: Every file that writes an OpenAI model name into a configuration.
_SHIPPED_FILES = (
    "Makefile",
    ".env.example",
    "deploy/helm/kubeintellect/values.yaml",
    "deploy/helm/kubeintellect/values-hetzner.yaml.example",
    "deploy/helm/kubeintellect/templates/secret.yaml",
    "packages/kubeintellect-server/app/cli.py",
)
_OPENAI_NAME = re.compile(r"OPENAI_(?:COORDINATOR|SUBAGENT)_MODEL|openai(?:Coordinator|Subagent)Model")
_MODEL_ID = re.compile(r"(?<![\w.])(?:gpt-[\w.-]*\w|o3(?:-[\w-]+)?)")


@pytest.mark.parametrize("name", ["OPENAI_COORDINATOR_MODEL", "OPENAI_SUBAGENT_MODEL"])
def test_the_server_default_has_no_shutdown_date(name):
    assert Settings.model_fields[name].default not in _RETIRING_OPENAI_MODELS


def test_a_new_openai_install_is_not_warned_about_its_own_defaults(caplog, monkeypatch):
    for name in ("OPENAI_COORDINATOR_MODEL", "OPENAI_SUBAGENT_MODEL", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    with caplog.at_level(logging.WARNING):
        Settings(_env_file=None, LLM_PROVIDER="openai", OPENAI_API_KEY="sk-x")
    assert "shutdown date" not in caplog.text


@pytest.mark.parametrize("relative", _SHIPPED_FILES)
def test_no_shipped_file_writes_a_retiring_openai_model(relative):
    offending = []
    for number, line in enumerate((V4 / relative).read_text(encoding="utf-8").splitlines(), 1):
        if not _OPENAI_NAME.search(line):
            continue
        offending += [
            f"{relative}:{number}: {model}"
            for model in _MODEL_ID.findall(line)
            if model in _RETIRING_OPENAI_MODELS
        ]
    assert not offending, offending
