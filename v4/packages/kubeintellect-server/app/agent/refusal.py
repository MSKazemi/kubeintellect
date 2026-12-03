"""What a "no" at the approval gate means for the rest of the turn.

A refused command used to return a bare "Action cancelled by user." and the rest was left to the
model. Live (2026-12-03) it read the cluster back and asked for the same change again; replayed, it
also reported the refused change as done. So both graphs now say that nothing ran, and refuse any
further change until the next user message, without asking again. Reading is unaffected.

Whether a change was refused is read from the turn's own messages: it survives a restart, and a
node that re-runs on resume reaches the same answer each time.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

CANCELLED = "Action cancelled by user."
"""What a tool returns when its approval prompt is not approved."""

REFUSED = (
    f"{CANCELLED} The change was not approved, so it did not run. Do not request it, or any other "
    "change, again in this turn. Say what was not done; the user can ask for a change in a new message."
)
BLOCKED = (
    "[Not run] A change was already refused in this turn, so this command did not run and no approval "
    "was requested. Do not retry it. Reading is still allowed; the user can ask for a change in a new message."
)

_changes_blocked: ContextVar[bool] = ContextVar("ki_changes_blocked", default=False)


def refused_this_turn(messages: Sequence[BaseMessage]) -> bool:
    """Whether a change was refused since the user last spoke."""
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return False
        if isinstance(message, ToolMessage) and str(message.content).startswith(
            REFUSED
        ):
            return True
    return False


@contextmanager
def blocking_changes(active: bool) -> Iterator[None]:
    """Run a tool call with changes blocked (or not). Carried into the thread a sync tool runs on."""
    token = _changes_blocked.set(active)
    try:
        yield
    finally:
        _changes_blocked.reset(token)


def changes_blocked() -> bool:
    return _changes_blocked.get()
