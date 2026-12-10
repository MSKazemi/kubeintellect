"""An autonomous investigation spends tokens, so it must show up in the spend metrics.

Only the chat endpoint bound a usage meter, and `TokenMeterCallback` does nothing without one:
every model call the watchtower made was missing from `kubeintellect_llm_calls_total` and
`kubeintellect_llm_tokens_total` — the spend nobody was watching was the spend nobody saw.

These tests go through the real `_run_turn` → `run_session` → `stream_events`, with a fake graph
that calls a fake chat model under the run config's callbacks.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from prometheus_client import REGISTRY

from app.autonomy import watchtower as wt
from app.core import usage

#: Prompt size of the one model call each investigation makes, told apart by session.
_SPEND = {"auto-a": (100, 10), "auto-b": (2000, 200)}


class _Graph:
    """Makes one model call, then does whatever `after` says (succeed, fail, hang)."""

    def __init__(self, after=None) -> None:
        self.after = after
        self.meters: dict[str, usage.UsageMeter | None] = {}

    async def aget_state(self, config):
        return SimpleNamespace(tasks=(), values={})

    async def astream_events(self, input_data, config, version):
        session_id = config["configurable"]["thread_id"]
        inp, out = _SPEND[session_id]
        reply = AIMessage(
            content="done",
            usage_metadata={"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out},
        )
        await GenericFakeChatModel(messages=iter([reply])).ainvoke("diagnose", config)
        self.meters[session_id] = usage.current_meter()
        if self.after is not None:
            await self.after(session_id)
        return
        yield  # pragma: no cover - makes this an async generator


@pytest.fixture
def graph(monkeypatch):
    fake = _Graph()

    async def _get_graph():
        return fake

    monkeypatch.setattr("app.agent.workflow.get_graph", _get_graph)
    monkeypatch.setattr("app.agent.workflow.get_langfuse_callbacks", lambda: [])
    monkeypatch.setattr(wt.settings, "CORTEX_V4_ENABLED", False)
    previous = usage._meter_var.set(None)
    yield fake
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


@pytest.mark.asyncio
async def test_an_investigation_is_counted_in_the_spend_metrics(graph):
    before = _spent()
    await wt._run_turn("diagnose", "auto-a", auto_approve=False)
    assert _delta(before) == (1, 100, 10)


@pytest.mark.asyncio
async def test_a_failed_investigation_is_still_counted(graph):
    async def fail(_session_id):
        raise RuntimeError("model went away")

    graph.after = fail
    before = _spent()
    await wt._run_turn("diagnose", "auto-a", auto_approve=False)
    assert _delta(before) == (1, 100, 10)


@pytest.mark.asyncio
async def test_an_investigation_that_times_out_is_still_counted(graph):
    async def hang(_session_id):
        await asyncio.sleep(60)

    graph.after = hang
    before = _spent()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(wt._run_turn("diagnose", "auto-a", auto_approve=False), 0.5)
    assert _delta(before) == (1, 100, 10)


@pytest.mark.asyncio
async def test_concurrent_investigations_do_not_share_a_meter(graph):
    both_called = asyncio.Event()

    async def wait_for_the_other(_session_id):
        if len(graph.meters) == 2:
            both_called.set()
        await asyncio.wait_for(both_called.wait(), 5)

    graph.after = wait_for_the_other
    await asyncio.gather(
        wt._run_turn("diagnose", "auto-a", auto_approve=False),
        wt._run_turn("diagnose", "auto-b", auto_approve=False),
    )
    for session_id, (inp, out) in _SPEND.items():
        meter = graph.meters[session_id]
        assert meter is not None, session_id
        assert (meter.llm_calls, meter.input_tokens, meter.output_tokens) == (1, inp, out)


@pytest.mark.asyncio
async def test_the_meter_does_not_outlive_the_turn(graph):
    await wt._run_turn("diagnose", "auto-a", auto_approve=False)
    assert graph.meters["auto-a"] is not None
    assert usage.current_meter() is None
