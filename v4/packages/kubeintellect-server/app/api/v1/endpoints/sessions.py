"""GET /v1/sessions/{session_id}/answer — what a session's last turn answered.

Read from the stored conversation (the graph checkpoint), not from the flight recorder, so it is not
part of the tamper-evident record. Always redacted. Same callers as the replay routes; a dashboard
key is not one of them.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.agent.session_answer import read_stored_answer
from app.agent.workflow import _pending_approvals, get_graph
from app.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter()


class SessionAnswer(BaseModel):
    session_id: str
    status: Literal["answered", "no_answer", "awaiting_approval", "unfinished"]
    question: str | None = None
    answer: str | None = None
    redaction_changed: bool = False


@router.get("/sessions/{session_id}/answer", response_model=SessionAnswer)
async def get_session_answer(session_id: str) -> SessionAnswer:
    try:
        graph = await get_graph()
        snapshot = await graph.aget_state({"configurable": {"thread_id": session_id}})
    except Exception as exc:
        # The type name only: a driver's message can carry the connection string.
        logger.warning(
            f"sessions: stored conversation unreadable session={session_id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=503,
            detail=(
                f"the stored conversation could not be read ({type(exc).__name__}) — this is "
                "not the same as there being no answer"
            ),
        ) from exc
    values = getattr(snapshot, "values", None) or {}
    if not values:
        raise HTTPException(
            status_code=404,
            detail=f"this server has no stored conversation for session '{session_id}'",
        )
    stored = read_stored_answer(
        values.get("messages") or [],
        awaiting_approval=bool(_pending_approvals(snapshot)),
        unfinished=bool(getattr(snapshot, "next", None)),
    )
    return SessionAnswer(session_id=session_id, **asdict(stored))
