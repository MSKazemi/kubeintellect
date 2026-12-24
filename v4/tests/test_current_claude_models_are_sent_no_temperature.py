"""Claude 4.7 and later answer 400 to a `temperature`, so the Cortex graph sends them none.

`_anthropic()` always passed `LLM_TEMPERATURE` (default 0.0), so setting `ANTHROPIC_LARGE_MODEL` or
`ANTHROPIC_SMALL_MODEL` to a current model made every model call fail.
"""
from __future__ import annotations

import asyncio
import sys
import types
from unittest.mock import patch

import pytest

from app.cortex import models
from app.detectors import authoring

OLDER = ["claude-sonnet-4", "claude-sonnet-4-6", "claude-sonnet-4-20250514", "claude-haiku-4-5-20251001",
         "claude-opus-4-1", "claude-opus-4-6", "claude-3-5-sonnet-20241022"]
CURRENT = ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5", "claude-opus-4-7", "claude-opus-4-8",
           "claude-sonnet-5", "claude-fable-5-2", "claude-a-model-released-tomorrow"]


def _built(model: str, temperature: float) -> dict:
    captured: dict = {}

    class FakeAnthropic:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    fake = types.ModuleType("langchain_anthropic")
    fake.ChatAnthropic = FakeAnthropic
    with patch.object(models.settings, "LLM_TEMPERATURE", temperature), \
         patch.object(models.settings, "ANTHROPIC_API_KEY", "sk-ant-test"), \
         patch.dict(sys.modules, {"langchain_anthropic": fake}):
        models._anthropic(model, streaming=False)
    return captured


@pytest.mark.parametrize("model", OLDER)
def test_an_older_model_still_gets_the_configured_temperature(model):
    assert _built(model, 0.0)["temperature"] == 0.0


@pytest.mark.parametrize("model", CURRENT)
@pytest.mark.parametrize("temperature", [0.0, 1.0])
def test_a_current_model_gets_no_temperature(model, temperature):
    assert "temperature" not in _built(model, temperature)


def test_a_detector_compiled_by_a_current_model_is_not_pinned_and_says_so():
    class FakeModel:
        model = "claude-haiku-5-5"

        def bind(self, **kwargs):
            raise AssertionError(f"bound {kwargs} to a model that rejects it")

        async def ainvoke(self, messages):
            return types.SimpleNamespace(content="{}")

    with patch.object(models.settings, "LLM_PROVIDER", "anthropic"), \
         patch.object(models, "get_specialist_llm", lambda: FakeModel()):
        _, provenance = asyncio.run(authoring.compile_nl_to_detect_block("pods stuck pending"))

    assert provenance["temperature"] is None
    assert provenance["model"] == "claude-haiku-5-5"


# These models refuse a replayed `thinking` block once anything before it has changed, and the graph
# sends the same conversation under a different system prompt at each step.
CHECKS_ITS_THINKING = ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5", "claude-fable-5-1",
                       "claude-fable-5-2"]


@pytest.mark.parametrize("model", CHECKS_ITS_THINKING)
def test_a_model_that_checks_its_thinking_is_told_to_drop_what_no_longer_matches(model):
    built = _built(model, 0.0)

    assert built["betas"] == ["thinking-binding-controls-2026-08-01"]
    assert built["thinking"] == {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}


@pytest.mark.parametrize("model", OLDER + ["claude-opus-4-8", "claude-sonnet-5"])
def test_other_models_keep_their_thinking_default(model):
    built = _built(model, 0.0)

    assert "thinking" not in built and "betas" not in built
