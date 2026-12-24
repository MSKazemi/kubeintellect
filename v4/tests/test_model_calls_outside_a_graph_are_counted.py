"""Model calls made outside a graph run have no request meter and no run callbacks.

The detector compiler, the postmortem narrative, the local-provider startup probe and the watchdog
fan-out all call a model that way, so none of them reached `kubeintellect_llm_calls_total` or
`kubeintellect_llm_tokens_total`.
"""
from __future__ import annotations

import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from prometheus_client import REGISTRY

from app.core import llm as llm_factory
from app.core import local_llm, usage
from app.detectors import authoring
from app.digest import postmortem
from app.sensorium.change_watchdog import WatchdogTask
from app.sensorium.watchdog_dispatch import investigate


@pytest.fixture(autouse=True)
def _no_meter():
    previous = usage._meter_var.set(None)
    yield
    usage._meter_var.reset(previous)


def _spent() -> tuple[float, float, float]:
    def value(name, **labels):
        return REGISTRY.get_sample_value(name, labels) or 0.0

    return (
        value("kubeintellect_llm_calls_total"),
        value("kubeintellect_llm_tokens_total", direction="input"),
        value("kubeintellect_llm_tokens_total", direction="output"),
    )


def _delta(before) -> tuple[float, ...]:
    return tuple(now - then for now, then in zip(_spent(), before))


def _reply(content: str = "ok", **kwargs) -> AIMessage:
    return AIMessage(
        content=content,
        usage_metadata={"input_tokens": 70, "output_tokens": 7, "total_tokens": 77},
        **kwargs,
    )


class _Model:
    """Answers every call with one reply; `bind`/`bind_tools` return itself."""

    def __init__(self, reply) -> None:
        self.reply = reply

    def bind(self, **_kwargs):
        return self

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, _messages):
        return self.reply


async def test_compiling_a_detector_is_counted(mocker):
    block = {"watch_predicates": [{"kind": "Pod", "status_regex": "^OOMKilled$"}]}
    mocker.patch("app.cortex.models.get_specialist_llm", return_value=_Model(_reply(json.dumps(block))))
    before = _spent()
    await authoring.compile_nl_to_detect_block("pods getting OOM killed")
    assert _delta(before) == (1, 70, 7)


async def test_a_compiler_that_cannot_be_called_counts_nothing(mocker):
    mocker.patch("app.cortex.models.get_specialist_llm", side_effect=RuntimeError("no llm"))
    before = _spent()
    with pytest.raises(authoring.CompilerUnavailable):
        await authoring.compile_nl_to_detect_block("anything")
    assert _delta(before) == (0, 0, 0)


async def test_a_postmortem_narrative_is_counted(mocker):
    mocker.patch.object(postmortem.settings, "POSTMORTEM_LLM_NARRATIVE", True)
    mocker.patch.object(postmortem, "_evidence_text", return_value="[#0] recorded")
    mocker.patch("app.cortex.models.get_synthesis_llm", return_value=_Model(_reply("Per [#0].")))
    before = _spent()
    assert await postmortem.synthesize_narrative({"timeline": [{}]}) == "Per [#0]."
    assert _delta(before) == (1, 70, 7)


async def test_the_local_provider_probe_is_counted(mocker):
    call = {"name": "get_pod_status", "args": {"namespace": "p", "pod": "a"}, "id": "c1"}
    mocker.patch.object(llm_factory, "_make_openai", lambda *a, **k: _Model(_reply("", tool_calls=[call])))
    before = _spent()
    await local_llm._probe_tool_call("role", "model", 16, "http://local.invalid/v1")
    assert _delta(before) == (1, 70, 7)


async def test_a_probe_the_model_fails_is_still_counted(mocker):
    mocker.patch.object(llm_factory, "_make_openai", lambda *a, **k: _Model(_reply("no tool call")))
    before = _spent()
    with pytest.raises(local_llm.LocalLLMUnavailable):
        await local_llm._probe_tool_call("role", "model", 16, "http://local.invalid/v1")
    assert _delta(before) == (1, 70, 7)


async def test_a_watchdog_investigation_is_counted_once():
    async def runner(state, config):
        await GenericFakeChatModel(messages=iter([_reply()])).ainvoke("investigate", config)
        return {}

    task = WatchdogTask(
        target="deploy/web", kind="image", objective="check", created_epoch=100.0,
        ttl_seconds=300, dedup_key="demo/image/deploy/web",
    )
    before = _spent()
    assert await investigate(task, runner=runner) == {}
    assert _delta(before) == (1, 70, 7)
    assert usage.current_meter() is None


async def test_a_call_already_metered_is_not_counted_again():
    before = _spent()
    with usage.metered() as meter:
        reply = await GenericFakeChatModel(messages=iter([_reply()])).ainvoke(
            "x", {"callbacks": [usage.TokenMeterCallback()]}
        )
        usage.record_unmetered_reply(reply)
    assert _delta(before) == (1, 70, 7)
    assert (meter.llm_calls, meter.total_tokens) == (1, 77)


def test_a_reply_that_reports_only_provider_token_usage_is_counted():
    reply = AIMessage(content="x", response_metadata={"token_usage": {"prompt_tokens": 5, "completion_tokens": 2}})
    before = _spent()
    usage.record_unmetered_reply(reply)
    assert _delta(before) == (1, 5, 2)
