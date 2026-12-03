"""Shared fault-isolation boundary for ReAct tool batches."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langgraph.errors import GraphBubbleUp, GraphInterrupt
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from app.agent import refusal
from app.core import metrics
from app.utils.logger import get_logger
from app.utils.redact import redact_secrets

logger = get_logger(__name__)


async def _isolate_tool_failure(
    request: ToolCallRequest,
    execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
) -> ToolMessage | Command:
    """Convert one ordinary failure to a result without weakening HITL.

    Only *ordinary* failures are isolated. Every LangGraph control-flow signal --
    ``GraphInterrupt`` (the HITL approval gate), ``ParentCommand`` (a tool routing the
    parent graph) and ``GraphDrained`` -- shares the ``GraphBubbleUp`` base class and
    must reach the runtime unchanged. Catching only ``GraphInterrupt`` would convert
    the other two into ordinary tool errors and silently break graph control flow.

    This is also where the default graph's tool metrics are recorded, because every one of
    its tool calls passes through here. ``ok`` means the tool returned, not that the command
    it ran succeeded.
    """
    call = request.tool_call
    name = call.get("name", "")
    # An unregistered name was written by the model, so as a metric label it is unbounded.
    label = name if request.tool is not None else metrics.UNKNOWN_TOOL
    started = time.perf_counter()
    state = request.state
    messages = state.get("messages") if isinstance(state, dict) else getattr(state, "messages", None)
    try:
        with refusal.blocking_changes(refusal.refused_this_turn(messages or [])):
            result = await execute(request)
    except GraphInterrupt:
        metrics.record_hitl_interrupt(label)
        raise
    except GraphBubbleUp:
        raise
    except Exception as exc:
        metrics.record_tool_call(label, "error", time.perf_counter() - started)
        command = (call.get("args") or {}).get("command")
        safe_command = (
            redact_secrets(command, max_chars=500) if isinstance(command, str) else ""
        )
        invocation = f" command={safe_command!r}" if safe_command else ""
        reason = redact_secrets(str(exc), max_chars=500)
        logger.warning(
            f"tool call failed independently: {name}{invocation}: {reason}",
            extra={"tool_name": name, "tool_call_id": call.get("id", "")},
        )
        return ToolMessage(
            tool_call_id=call.get("id", ""),
            name=name,
            status="error",
            content=f"Tool error: {name}{invocation}: {reason}",
        )
    if isinstance(result, ToolMessage) and result.content == refusal.CANCELLED:
        result = result.model_copy(update={"content": refusal.REFUSED})
    if request.tool is None:
        metrics.record_tool_call(label, "unknown_tool")
    else:
        failed = isinstance(result, ToolMessage) and result.status == "error"
        metrics.record_tool_call(
            label, "error" if failed else "ok", time.perf_counter() - started
        )
    return result


def fault_isolated_tool_node(tools: Sequence[BaseTool]) -> ToolNode:
    """Build a parallel ToolNode where each ordinary call fails independently."""
    return ToolNode(tools, awrap_tool_call=_isolate_tool_failure)
