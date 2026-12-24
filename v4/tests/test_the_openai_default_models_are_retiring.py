"""OpenAI retires the models KubeIntellect defaults to (2027-01-14).

Two things have to hold before the default can change: the Qwen substitution must not
depend on what the default happens to be, and an operator on a retiring model must be told.
"""
from __future__ import annotations

import logging

import pytest

from app.core.config import Settings


class _LaterDefaults(Settings):
    """Settings as they will look once the shipped OpenAI defaults move on."""

    OPENAI_COORDINATOR_MODEL: str = "gpt-6-luna"
    OPENAI_SUBAGENT_MODEL: str = "gpt-6-luna"


@pytest.fixture(autouse=True)
def _no_model_env(monkeypatch):
    for name in ("OPENAI_COORDINATOR_MODEL", "OPENAI_SUBAGENT_MODEL", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def _qwen(cls: type[Settings] = _LaterDefaults, **kw) -> Settings:
    return cls(_env_file=None, LLM_PROVIDER="qwen", OPENAI_API_KEY="sk-x", **kw)


class TestQwenSubstitutionFollowsTheDefault:
    def test_unset_models_are_replaced_after_a_default_change(self):
        s = _qwen()
        assert s.OPENAI_COORDINATOR_MODEL == "qwen-max"
        assert s.OPENAI_SUBAGENT_MODEL == "qwen-plus"

    def test_formerly_shipped_defaults_written_to_a_config_file_are_replaced(self):
        # `kubeintellect init` and the Helm chart write the default out explicitly.
        s = _qwen(OPENAI_COORDINATOR_MODEL="gpt-4o", OPENAI_SUBAGENT_MODEL="gpt-4o-mini")
        assert s.OPENAI_COORDINATOR_MODEL == "qwen-max"
        assert s.OPENAI_SUBAGENT_MODEL == "qwen-plus"

    def test_a_chosen_model_is_kept(self):
        s = _qwen(OPENAI_COORDINATOR_MODEL="qwen-turbo", OPENAI_SUBAGENT_MODEL="qwen3-coder")
        assert s.OPENAI_COORDINATOR_MODEL == "qwen-turbo"
        assert s.OPENAI_SUBAGENT_MODEL == "qwen3-coder"


def _retirement_warnings(caplog, **kw) -> list[str]:
    kw.setdefault("LLM_PROVIDER", "openai")
    kw.setdefault("OPENAI_API_KEY", "sk-x")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        Settings(_env_file=None, **kw)
    return [r.getMessage() for r in caplog.records if "shutdown date" in r.getMessage()]


#: What `kubeintellect init` and the chart wrote before the default moved.
_FORMER = {"OPENAI_COORDINATOR_MODEL": "gpt-4o", "OPENAI_SUBAGENT_MODEL": "gpt-4o-mini"}


class TestRetiringModelWarning:
    def test_former_defaults_are_reported_with_date_and_setting(self, caplog):
        coordinator, subagent = _retirement_warnings(caplog, **_FORMER)
        assert coordinator.startswith("OPENAI_COORDINATOR_MODEL=gpt-4o:")
        assert "2027-01-14" in coordinator
        assert "gpt-4o-2024-08-06" in coordinator
        assert subagent.startswith("OPENAI_SUBAGENT_MODEL=gpt-4o-mini:")
        assert "2027-01-14" in subagent

    @pytest.mark.parametrize(
        ("model", "date"),
        [
            ("gpt-4o-2024-11-20", "2027-01-14"),
            ("gpt-4.1-mini", "2027-01-14"),
            ("ft:gpt-4o-mini-2024-07-18:acme::abc123", "2027-01-14"),
            ("o3", "2026-12-11"),
            ("gpt-5.1", "2027-04-01"),
        ],
    )
    def test_other_retiring_models(self, caplog, model, date):
        found = _retirement_warnings(
            caplog, OPENAI_COORDINATOR_MODEL=model, OPENAI_SUBAGENT_MODEL="gpt-6-luna"
        )
        assert len(found) == 1 and date in found[0], found

    @pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-5.4", "gpt-4o-2024-05-13", "my-finetune"])
    def test_a_model_the_page_does_not_list_is_not_reported(self, caplog, model):
        assert _retirement_warnings(
            caplog, OPENAI_COORDINATOR_MODEL=model, OPENAI_SUBAGENT_MODEL=model
        ) == []

    def test_openai_regional_host_is_still_openai(self, caplog):
        assert _retirement_warnings(caplog, OPENAI_BASE_URL="https://eu.api.openai.com/v1", **_FORMER)

    @pytest.mark.parametrize(
        "kw",
        [
            {"OPENAI_BASE_URL": "http://litellm.local:4000/v1"},
            {"LLM_PROVIDER": "local"},
            {"LLM_PROVIDER": "qwen"},
            {"LLM_PROVIDER": "azure"},
        ],
    )
    def test_not_reported_when_openai_does_not_serve_the_model(self, caplog, kw):
        assert _retirement_warnings(caplog, **_FORMER, **kw) == []
