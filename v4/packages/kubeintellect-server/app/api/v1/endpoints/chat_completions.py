"""
POST /v1/chat/completions — OpenAI-compatible SSE streaming endpoint.

Wire format (unchanged — kube_q consumes this without modification):
  data: {"id":"...","object":"chat.completion.chunk","choices":[{"delta":{"content":"..."},"index":0}]}\n\n
  data: [DONE]\n\n

Phase 2 additions:
  • First frame carries a stream.start handshake with protocol_version.
  • SSE keepalive comments (": heartbeat") every 15 s of queue silence.
  • ki_event side-channel now includes tool_result events.
  • HITL interrupts remain embedded in a content chunk + hitl_data fields.

HITL side-channel fields (on the choices entry):
  "hitl_required": true, "action_id": "...", "risk_level": "...", "human_summary": "..."
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from ki_protocol import wire
from pydantic import BaseModel

from app.agent.workflow import run_session
from app.core.usage import start_request_meter
from app.api.v1.auth import get_user_role
from app.api.v1.session_access import SESSION_CLOSED_MESSAGE, may_write
from app.db.audit import log_request as _audit_log
from app.streaming.emitter import PROTOCOL_VERSION, prepare_session
from app.streaming.emitter import stream as emitter_stream
from app.utils.logger import get_logger, request_id_var
from app.utils.redact import excerpt_for_log

logger = get_logger(__name__)

router = APIRouter()


# ── Request / Response models ─────────────────────────────────────────────────


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str = "kubeintellect"
    messages: list[ChatMessage]
    stream: bool = True
    user: str = "default"
    auto_approve: bool = False   # skip HITL gates for this request (testing / trusted sessions)


# ── SSE chunk builders ────────────────────────────────────────────────────────


def _make_chunk(
    completion_id: str,
    content: str,
    *,
    finish_reason: str | None = None,
    hitl_data: dict | None = None,
) -> str:
    delta: dict = {"content": content, "role": "assistant"} if content else {}
    choice: dict = {
        "index": 0,
        "delta": delta,
        "finish_reason": finish_reason,
    }
    if hitl_data:
        choice.update(hitl_data)

    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "kubeintellect",
        "choices": [choice],
    }
    return f"data: {json.dumps(payload)}\n\n"


def _make_ki_event_chunk(completion_id: str, ki_event: dict) -> str:
    """Emit a side-channel ki_event chunk (empty choices, ki_event at top level)."""
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "kubeintellect",
        "ki_event": ki_event,
        "choices": [],
    }
    return f"data: {json.dumps(payload)}\n\n"


def _done_chunk() -> str:
    return "data: [DONE]\n\n"


# ── Typed event → SSE frame ───────────────────────────────────────────────────


def _serialise_event(completion_id: str, event: dict) -> str | None:
    """Convert a serialised typed Event dict to an SSE frame string."""
    event_type = event.get("type")

    if event_type == "status":
        return _make_ki_event_chunk(completion_id, {
            "type": "status",
            "phase": event["phase"],
            "message": event["message"],
        })

    if event_type == "tool_call":
        command = event.get("command")
        message = f"Running: {command}" if command else f"Calling {event['tool']}"
        return _make_ki_event_chunk(completion_id, {
            "type": "tool_call",
            "tool": event["tool"],
            "message": message,
        })

    if event_type == "tool_result":
        # New in Phase 2 — kube_q ignores unknown ki_event types
        return _make_ki_event_chunk(completion_id, {
            "type": "tool_result",
            "tool": event["tool"],
            "output": event["output"],
        })

    if event_type == "token":
        return _make_chunk(completion_id, event["content"])

    if event_type == "plan":
        return _make_ki_event_chunk(completion_id, {
            "type": "plan",
            "steps": event["steps"],
        })

    if event_type == "hitl_request":
        action_id = event.get("action_id", str(uuid.uuid4()))
        risk_level = event["risk_level"]
        command = event["command"]
        stdin_yaml = event.get("stdin_yaml")
        cluster = event.get("cluster")

        hitl_payload = {
            "hitl_required": True,
            "action_id": action_id,
            "risk_level": risk_level,
            "human_summary": f"{command} (cluster: {cluster})" if cluster else command,
        }
        risk_emoji = "🔴" if risk_level == "high" else "🟡"
        message = (
            f"\n\n---\n"
            f"{risk_emoji} **Approval Required** — risk level: `{risk_level.upper()}`\n\n"
            f"**Command:**\n```\n{command}\n```\n"
        )
        if cluster:
            message += f"\n**Cluster:** `{cluster}` (not this deployment's own cluster)\n"
        if stdin_yaml:
            preview = stdin_yaml if len(stdin_yaml) <= 3_000 else stdin_yaml[:3_000] + "\n... [truncated]"
            message += f"\n**YAML to apply:**\n```yaml\n{preview}\n```\n"
        message += "\n**Type `yes` or `/approve` to proceed, or `no` / `/deny` to cancel.**"
        return _make_chunk(completion_id, message, hitl_data=hitl_payload)

    if event_type == "error":
        return _make_chunk(completion_id, f"\n\n**Error:** {event['error']}", finish_reason="stop")

    # FinalEvent (type == "final") is handled by the stream loop exit; skip it.
    return None


# ── Main endpoint ─────────────────────────────────────────────────────────────


@router.post("/chat/completions")
async def chat_completions(request: Request, body: ChatCompletionRequest):
    req_id = str(uuid.uuid4())
    request_id_var.set(req_id)

    user_messages = [m for m in body.messages if m.role == "user"]
    if not user_messages:
        raise HTTPException(status_code=422, detail="No user message provided")

    user_message = user_messages[-1].content
    # X-Session-ID ties this request to a LangGraph thread (enables HITL resume)
    session_id = request.headers.get("X-Session-ID", str(uuid.uuid4()))
    user_id = body.user or "default"
    user_role = get_user_role(request)

    logger.info(
        f"chat_completions: session={session_id} user={user_id} role={user_role} "
        f"msg={excerpt_for_log(user_message)!r}"
    )

    if not body.stream:
        raise HTTPException(status_code=422, detail="Only stream=true is supported")

    if not await may_write(session_id, user_role):
        logger.warning(f"chat_completions: role={user_role} may not write into session={session_id}")
        raise HTTPException(status_code=403, detail=SESSION_CLOSED_MESSAGE)
    # Reset the session queue for this turn (keeps accumulated history). Here, with no await after the check above,
    # so that no other request can come between the two.
    queue = prepare_session(session_id)

    t0 = time.monotonic()
    return StreamingResponse(
        _stream(user_message, session_id, user_id, user_role, queue, body.auto_approve,
                audit_meta=(req_id, session_id, user_id, user_role,
                            str(request.url.path), request.method, t0)),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


async def _stream(
    user_message: str,
    session_id: str,
    user_id: str,
    user_role: str,
    queue: asyncio.Queue,
    auto_approve: bool = False,
    audit_meta: tuple | None = None,
) -> AsyncIterator[str]:
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # ── Protocol handshake (first frame) ──────────────────────────────────────
    yield f"data: {json.dumps({'protocol_version': PROTOCOL_VERSION, 'object': 'stream.start', 'session_id': session_id})}\n\n"

    # ── Start workflow as background task ─────────────────────────────────────
    # The meter is bound BEFORE create_task, deliberately. `asyncio.create_task` copies the
    # current context, so a meter bound after this line would be invisible to the workflow and
    # every request would report zero. Binding first means the task inherits this same mutable
    # meter and its mutations are visible here when the stream ends.
    meter = start_request_meter()
    task = asyncio.create_task(
        run_session(user_message, session_id, user_id, user_role, auto_approve=auto_approve)
    )

    try:
        async for event_dict in emitter_stream(session_id, heartbeat_interval=15.0, queue=queue):
            if event_dict is None:
                # Queue was silent for 15 s — emit SSE keepalive comment.
                yield ": heartbeat\n\n"
                continue

            chunk = _serialise_event(completion_id, event_dict)
            if chunk:
                yield chunk

        # Normal completion. Usage goes out before the terminator so a client that stops at
        # `finish_reason` still sees it — and it is emitted even when every count is zero,
        # because "the model was called 40 times and reported no tokens" is an instrumentation
        # gap the caller needs to be able to tell apart from a cheap request.
        _usage = meter.as_dict()
        yield _make_ki_event_chunk(
            completion_id,
            wire.UsageEvent(
                session_id=session_id,
                prompt_tokens=_usage["prompt_tokens"],
                completion_tokens=_usage["completion_tokens"],
                total_tokens=_usage["total_tokens"],
                llm_calls=_usage["llm_calls"],
            ).model_dump(),
        )
        yield _make_chunk(completion_id, "", finish_reason="stop")
        yield _done_chunk()

    except Exception as exc:
        logger.error(f"stream error session={session_id}: {exc}", exc_info=True)
        # Machine-readable first. The terminal frames below are byte-identical to the ones a
        # successful answer sends — `finish_reason: "stop"` then `[DONE]` — so without this
        # side-channel event the only thing distinguishing a crash from an answer is prose
        # inside `content`. A scripted consumer cannot read prose: `kq -q` scored the
        # `[Error: …]` text as a non-empty answer and exited 0, which in CI is indistinguishable
        # from success. The content chunk is kept so OpenAI-compatible clients that ignore the
        # side channel still surface the reason rather than an unexplained empty completion.
        # `fatal` is what separates this from the error events emitted mid-turn when a single
        # tool fails and the agent recovers and still answers. Those must keep counting as
        # answers; this one ended the turn. Older clients ignore the key and behave as before.
        yield _make_ki_event_chunk(
            completion_id, {"type": "error", "fatal": True, "message": str(exc)}
        )
        yield _make_chunk(completion_id, f"\n\n[Error: {exc}]", finish_reason="stop")
        yield _done_chunk()

    finally:
        # Cancel the background task on client disconnect or error; await to
        # let LangGraph clean up (checkpoint writes, etc.).
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        if audit_meta:
            req_id_, sid_, uid_, role_, path_, method_, t0_ = audit_meta
            asyncio.create_task(_audit_log(
                request_id=req_id_,
                session_id=sid_,
                user_id=uid_,
                user_role=role_,
                path=path_,
                method=method_,
                status_code=200,
                duration_ms=round((time.monotonic() - t0_) * 1000, 1),
            ))
