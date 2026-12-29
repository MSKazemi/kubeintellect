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



@pytest.mark.parametrize(
    ("provider", "base_url"),
    [
        ("local", "http://localhost:11434/v1"),
        ("openai", "https://gateway.example/v1"),
    ],
)
def test_openai_options_are_not_applied_to_compatible_endpoints(provider, base_url):
    with (
        patch.object(llm.settings, "LLM_PROVIDER", provider),
        patch.object(llm.settings, "OPENAI_BASE_URL", base_url),
    ):
        assert llm._openai_model_options("gpt-6.2-sol") == {}


def test_cortex_reply_text_reads_response_text_blocks():
    from app.cortex.models import reply_text
    from langchain_core.messages import AIMessage

    response = AIMessage(
        content=[
            {"type": "text", "text": "The pod is pending. "},
            {"type": "text", "text": "The PVC is not bound."},
        ]
    )

    assert reply_text(response) == "The pod is pending. The PVC is not bound."
