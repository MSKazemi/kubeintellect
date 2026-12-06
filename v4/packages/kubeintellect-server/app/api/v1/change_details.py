"""Who may read what a waiting change is.

A stored approval request holds the command, and for `apply` the whole manifest. Only keys that
can decide a change (superadmin, admin, operator) get those back. Any other key, and any role
this code does not know, still sees that an approval was asked for and at what risk, but not
what it was for. Unknown roles fail closed on purpose: a new role starts with less, not more.

The request is not the only frame that names the change: the tool call that raised it and the
state captured before it carry the same command, so those are held back too. A command that was
never the subject of an approval request stays visible; reading what an investigation ran is
the point of a replay.
"""

from __future__ import annotations

WITHHELD = "Not shown to a read-only key."
DECIDERS = frozenset({"superadmin", "admin", "operator"})


def _words(command: object) -> set[str]:
    if not isinstance(command, str):
        return set()
    return {
        w for w in command.split() if w != "kubectl" and not w.startswith("--context")
    }


def _same_change(a: object, b: object) -> bool:
    """The server may add `kubectl` or a namespace to the command it asks about, so one side contains the other."""
    x, y = _words(a), _words(b)
    return bool(x) and bool(y) and (x <= y or y <= x)


def for_role(frames: list[dict], role: str) -> list[dict]:
    """The frames as `role` may read them. Never changes the stored frames."""
    if role in DECIDERS:
        return list(frames)
    asked = [f.get("command") for f in frames if f.get("type") == "hitl_request"]
    out: list[dict] = []
    for frame in frames:
        frame = dict(frame)
        if frame.get("type") == "hitl_request":
            frame["command"] = WITHHELD
            if frame.get("stdin_yaml"):
                frame["stdin_yaml"] = WITHHELD
        elif "command" in frame and any(
            _same_change(frame["command"], c) for c in asked
        ):
            frame["command"] = WITHHELD
        out.append(frame)
    return out


def digest_for_role(digest: dict, role: str) -> dict:
    """The morning digest as `role` may read it: a captured change's command is a change's command too."""
    if role in DECIDERS:
        return digest
    out = dict(digest)
    out["rollback_points"] = [
        {**point, "command": WITHHELD} for point in digest.get("rollback_points", [])
    ]
    return out
