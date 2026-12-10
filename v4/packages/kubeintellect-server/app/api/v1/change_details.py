"""Who may read what a waiting change is.

A stored approval request holds the command, and for `apply` the whole manifest. Only keys that
can decide a change (superadmin, admin, operator) get those back. Any other key, and any role
this code does not know, still sees that an approval was asked for and at what risk, but not
what it was for. Unknown roles fail closed on purpose: a new role starts with less, not more.

The request is not the only frame that names the change: the tool call that raised it carries the
same command, so that is held back too. A rollback point and an automatic investigation's outcome
name a command only when it is a change, so theirs are held back whether or not a request is on
record, with the manifests captured before a change and the notes on that capture, which name the objects. An effect
ledger row (ADR-008) is likewise only ever about a change, and says it in several fields.
Any other command stays visible; reading what an investigation ran is the point of a replay.
"""

from __future__ import annotations

WITHHELD = "Not shown to a read-only key."
DECIDERS = frozenset({"superadmin", "admin", "operator"})
# Record kinds that only ever name a change: the state captured before one, and how an automatic investigation ended.
_ALWAYS_A_CHANGE = frozenset({"rollback_point", "autonomy_outcome"})
# The effect ledger's mirror rows (`db.effect_log.MIRROR_KIND`). What a row may keep is listed, not what it may not,
# so that a field added to the ledger later is withheld until somebody decides otherwise.
_LEDGER = "effect_log"
_LEDGER_SHOWN = frozenset({
    "type", "effect_kind", "effect_seq", "effect_hash", "tool", "purpose", "outcome", "approver", "rollback_point",
    "branch_id",
})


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
        elif frame.get("type") in _ALWAYS_A_CHANGE:
            # Not matched against the request: a rollback point's command is rebuilt from the split
            # arguments, so a quoted one no longer compares word for word.
            for key in ("command", "pending_command"):
                if frame.get(key):
                    frame[key] = WITHHELD
            for key in ("pre_state", "capture_notes"):
                if frame.get(key):
                    frame[key] = [WITHHELD]
        elif frame.get("type") == _LEDGER:
            frame = {k: v for k, v in frame.items() if k in _LEDGER_SHOWN}
            frame["command"] = WITHHELD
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
        {**point, "command": WITHHELD, **({"capture_notes": [WITHHELD]} if point.get("capture_notes") else {})}
        for point in digest.get("rollback_points", [])
    ]
    return out
