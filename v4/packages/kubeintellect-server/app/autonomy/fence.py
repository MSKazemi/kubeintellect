"""Write fence for autonomous investigations on a replica that has stood down.

Losing the singleton lock stops the sensorium, but an investigation already running is a task of its own and may
still be holding authority to change the cluster, while the new leader's watchtower works the same finding. The task
is not cancelled: a kubectl call runs in a worker thread that cancelling does not stop, and cancelling the task would
drop the report and the recorded outcome with it. Instead every further write of that investigation is refused
(`run_kubectl`); a write already handed to kubectl finishes, and nothing is left waiting for an approval.

The fence is per investigation and lasts until it ends. Regaining leadership does not lift it, because a peer may
have led in between. It never applies to a person answering a prompt from chat: their authority is their own role.
"""
from __future__ import annotations

REFUSAL = (
    "[Denied] This replica is no longer the leader, so this investigation may not change the cluster; nothing was "
    "run. Do not try another way: report what you found and what is left to do."
)

# session id of every autonomous investigation scheduled or running here -> stood down since it was scheduled.
# Read from the tool's worker thread: single dict operations only.
_sessions: dict[str, bool] = {}


def register(session_id: str) -> None:
    """Track an investigation from the moment it is scheduled. Never lifts a fence already set."""
    _sessions.setdefault(session_id, False)


def release(session_id: str) -> None:
    _sessions.pop(session_id, None)


def stand_down() -> int:
    """Fence every investigation scheduled or running now; returns how many."""
    for session_id in list(_sessions):
        _sessions[session_id] = True
    return len(_sessions)


def fenced(session_id: str) -> bool:
    return _sessions.get(session_id, False)
