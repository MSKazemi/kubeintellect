"""What the GPT-6.1 / GPT-6.2 switch to the Responses API (#385) reaches beyond the request options.

Replies arrive as a list of content blocks, and the models refuse `temperature`, including one
bound to a single call.
"""

from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.nodes.coordinator import _compress_dropped_messages, _extract_plan
from app.core import llm
from app.detectors import authoring

_PLAN = "INVESTIGATION_PLAN:\n- Read pod status\n- Check recent events\n- Inspect the deployment\n\n"
_REASONING = {"type": "reasoning", "id": "rs_1", "summary": []}
_CALL = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call_1",
    "name": "run_kubectl",
    "arguments": "{}",
}


def _openai(model: str):
    """Settings for `model` on OpenAI's own API, for both model tiers."""
    return (
        patch.object(llm.settings, "LLM_PROVIDER", "openai"),
        patch.object(llm.settings, "OPENAI_BASE_URL", None),
        patch.object(llm.settings, "OPENAI_API_KEY", "sk-test"),
        patch.object(llm.settings, "OPENAI_SUBAGENT_MODEL", model),
        patch.object(llm.settings, "OPENAI_COORDINATOR_MODEL", model),
    )


def _message(text: str) -> AIMessage:
    return AIMessage(
        content=[_REASONING, {"type": "text", "text": text, "id": "msg_1"}, _CALL],
        tool_calls=[{"name": "run_kubectl", "args": {}, "id": "call_1"}],
    )


class TestPlanExtractionKeepsTheReply:
    def test_only_the_plan_leaves_the_message(self):
        _, (cleaned,) = _extract_plan([_message(_PLAN + "Starting now.")])

        assert cleaned.content == [
            _REASONING,
            {"type": "text", "text": "Starting now.", "id": "msg_1"},
            _CALL,
        ]

    def test_a_text_block_that_was_only_the_plan_is_dropped_not_left_empty(self):
        plan, (cleaned,) = _extract_plan([_message(_PLAN)])

        assert len(plan) == 3
        assert cleaned.content == [_REASONING, _CALL]


class TestTheNextRoundReplaysTheCleanedReply:
    def test_reasoning_and_the_tool_call_go_back_with_it(self):
        _, (cleaned,) = _extract_plan([_message(_PLAN + "Starting now.")])
        messages = [
            HumanMessage(content="why pending?"),
            cleaned,
            ToolMessage(tool_call_id="call_1", content="ok"),
        ]

        patches = _openai("gpt-6.2-sol")
        for p in patches:
            p.start()
        try:
            client = llm._make_openai("gpt-6.2-sol")
            items = client._get_request_payload(messages)["input"]
        finally:
            for p in reversed(patches):
                p.stop()

        assert [item.get("type", "message") for item in items] == [
            "message",
            "reasoning",
            "message",
            "function_call",
            "function_call_output",
        ]
        assert "INVESTIGATION_PLAN" not in str(items)


class TestHistorySummaryKeepsBlockReplies:
    def test_an_answer_that_arrived_as_blocks_is_summarised(self):
        answer = AIMessage(content=[_REASONING, {"type": "text", "text": "The PVC is not bound."}])

        summary = _compress_dropped_messages([HumanMessage(content="why pending?"), answer])

        assert "- Assistant: The PVC is not bound." in summary


class TestDetectorAuthoringSendsNoTemperature:
    def _bound_kwargs(self, model: str) -> dict:
        from app.cortex import models

        patches = _openai(model)
        for p in patches:
            p.start()
        models.get_specialist_llm.cache_clear()
        try:
            _, pinned = authoring._authoring_llm()
            return dict(getattr(pinned, "kwargs", {}))
        finally:
            models.get_specialist_llm.cache_clear()
            for p in reversed(patches):
                p.stop()

    def test_a_model_that_refuses_temperature_is_not_pinned(self):
        assert "temperature" not in self._bound_kwargs("gpt-6.1-terra")

    def test_a_model_that_takes_temperature_is_still_pinned(self):
        assert self._bound_kwargs("gpt-6-luna")["temperature"] == 0.0
