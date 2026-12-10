"""Who may write into a chat session.

The session id is a header the client sends, so knowing it was enough to write into the session. For a key that
cannot decide a change that gave away three things: the model answered it from an operator's history, the operator's
next turn read what it had added, and a request made while the operator's turn was running took over the event queue
and received its approval request.
"""
from __future__ import annotations

from app.agent import workflow
from app.api.v1.change_details import DECIDERS

SESSION_CLOSED_MESSAGE = (
    "This session is closed to read-only keys. Nothing was sent to the agent and nothing was changed. "
    "Start a new session, or use an operator or admin key."
)

# Sessions an operator or admin has asked to write in, in this process. The stored record (`writer_roles`) appears
# only once that turn has reached the checkpointer; this covers the time before.
_claimed: set[str] = set()

# Ids the server writes its own records under, and that a caller can work out in advance: an automatic investigation
# (`auto-<finding id>`) and the detectors' firings (`findings:<cluster>`, `shadow-findings:<cluster>`).
_SERVER_ID_PREFIXES = ("auto-", "findings:", "shadow-findings:")


async def may_write(session_id: str, role: str) -> bool:
    """May this caller start a turn in the session?

    Ask before touching the session's event queue, and take the queue without awaiting anything in between.
    """
    if role in DECIDERS:
        _claimed.add(session_id)
        return True
    if session_id.startswith(_SERVER_ID_PREFIXES):
        return False
    graph = await workflow.get_graph()
    snapshot = await graph.aget_state({"configurable": {"thread_id": session_id}})
    stored = snapshot.values or {}
    # A conversation stored before this record existed cannot be told from an operator's, so it is closed too.
    writers = set(stored.get("writer_roles") or ())
    if stored and (not writers or writers & DECIDERS):
        return False
    return session_id not in _claimed  # read last: one may have arrived while the store was being read
