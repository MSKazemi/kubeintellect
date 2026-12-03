"""Lets a graph step learn that a tool call has just changed the cluster.

LangGraph repeats a whole step when it resumes from an interrupt. A step that runs several tool
calls must therefore end as soon as one of them has changed something, before a later call can
stop at the approval gate; otherwise the change is made again on resume.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

# A list, not a flag: a sync tool runs on a worker thread with a *copy* of the context, so only a
# mutation of a shared object reaches the caller.
_changes: ContextVar[list[str] | None] = ContextVar("ki_changes_made", default=None)


@contextmanager
def watching_for_changes() -> Iterator[list[str]]:
    """Collect the commands that change the cluster while the block runs."""
    changes: list[str] = []
    token = _changes.set(changes)
    try:
        yield changes
    finally:
        _changes.reset(token)


def record_change(command: str) -> None:
    """Called by a tool just before it runs a command that changes something."""
    changes = _changes.get()
    if changes is not None:
        changes.append(command)
