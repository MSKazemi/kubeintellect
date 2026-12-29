from unittest.mock import patch

import pytest
from langchain_core.tools import tool

from app.core import llm


@tool
def check_status(name: str) -> str:
    """Return a status for a named resource."""
    return name


def _request_payload(model_name: str, base_url: str | None = None) -> dict:
    with (
        patch.object(llm.settings, "LLM_PROVIDER", "openai"),
        patch.object(llm.settings, "OPENAI_BASE_URL", base_url),
        patch.object(llm.settings, "OPENAI_API_KEY", "sk-test"),
    ):
        client = llm._make_openai(model_name, temperature=0.7)

    bound = client.bind_tools([check_status])
    return client._get_request_payload([("human", "check the API")], **bound.kwargs)


@pytest.mark.parametrize(
    "model_name",
    [
        "gpt-6.1-terra",
        "gpt-6.2-sol",
        "gpt-6.1-terra-2026-12-25",
        "gpt-6.2-sol-2026-12-25",
    ],
)
def test_current_gpt_models_use_responses_api_without_temperature(model_name):
    payload = _request_payload(model_name)

    assert "input" in payload
    assert "messages" not in payload
    assert "temperature" not in payload
    assert "reasoning_effort" not in payload
    assert payload["tools"]


@pytest.mark.parametrize("model_name", ["gpt-6-sol", "gpt-6-luna"])
def test_existing_gpt_6_models_keep_chat_completions_options(model_name):
    payload = _request_payload(model_name)

    assert "messages" in payload
    assert payload["temperature"] == 0.7
    assert payload["reasoning_effort"] == "none"
