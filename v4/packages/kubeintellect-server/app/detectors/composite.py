"""Composite detectors: AND (`all_of`), NOT (`none_of`) and a temporal window (#21).

All conditions of one composite describe ONE object, over the watch stream only:

- a **Pod / Node status** condition is a level: it holds while the latest status matches, and
  while the stream that delivered it is up — after a drop the status is unknown until it is
  delivered again;
- an **Event** condition is an edge: it holds for `window_seconds` after the last match,
  counted from when the event happened (from receipt if it does not say);
- `none_of` takes status conditions only. It holds when a status is KNOWN and does not
  match. An object the engine has no status for is unknown, not "not in that state". An
  Event cannot be negated at all: "no such event seen" is indistinguishable from an event
  stream that is not being delivered. A Pod or Node whose status is `Unknown` can match a
  condition that names it, but satisfies no negation and ends no episode.

A block that cannot be evaluated as written is refused whole, with the reason. Loading it
minus the part that was not understood would drop a condition and widen the detector.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, fields

from app.detectors.models import DetectBlock, WatchPredicate
from app.detectors.predicate_shape import predicate_health_errors, predicate_liveness_errors
from app.sensorium.observations import CLUSTER_SCOPE, Observation

#: The `detect:` keys that make a block composite.
COMPOSITE_KEYS = ("all_of", "none_of")
_OTHER_PREDICATE_KEYS = ("watch_predicates", "trend_predicates", "promql")
_CONDITION_FIELDS = tuple(f.name for f in fields(WatchPredicate))
_STATUS_OBSERVATIONS = {"pod_status": "Pod", "node_status": "Node"}


@dataclass(frozen=True)
class Composite:
    all_of: tuple[WatchPredicate, ...]
    none_of: tuple[WatchPredicate, ...]
    window_seconds: int
    object_kind: str          # the one kind of object every condition is about


def _condition(entry: object, where: str) -> WatchPredicate:
    if not isinstance(entry, dict) or not entry.get("kind"):
        raise ValueError(f"{where} is not a mapping with a `kind`")
    unknown = sorted(str(k) for k in entry if k not in _CONDITION_FIELDS)
    if unknown:
        raise ValueError(f"{where} has unknown field(s) {', '.join(unknown)}")
    try:
        regexes = {
            name: re.compile(entry[name]) if entry.get(name) else None
            for name in ("status_regex", "reason_regex", "message_regex")
        }
    except (re.error, TypeError) as exc:
        raise ValueError(f"{where} has an invalid regex: {exc}") from exc
    condition = WatchPredicate(
        kind=str(entry["kind"]), involved_kind=entry.get("involved_kind"), **regexes
    )
    errors = predicate_liveness_errors(condition)
    if condition.kind == "Event":
        errors += predicate_health_errors(condition)       # an Event matching every Warning
        if not condition.involved_kind:
            errors.append(
                "an Event condition in a composite needs involved_kind — without it a "
                "same-named object of another kind would satisfy it"
            )
    if errors:
        raise ValueError(f"{where}: {errors[0]}")
    return condition


def parse_composite(raw: dict) -> Composite:
    """The composite form of a `detect:` mapping. Raises ValueError, naming what is wrong."""
    mixed = [k for k in _OTHER_PREDICATE_KEYS if raw.get(k)]
    if mixed:
        raise ValueError(
            f"all_of/none_of cannot be combined with {', '.join(mixed)} in one detect block"
        )
    lists: dict[str, tuple[WatchPredicate, ...]] = {}
    for key in COMPOSITE_KEYS:
        entries = raw.get(key)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ValueError(f"{key} must be a list")
        lists[key] = tuple(_condition(e, f"{key}[{i}]") for i, e in enumerate(entries))
    all_of, none_of = lists["all_of"], lists["none_of"]

    if not any(c.kind == "Event" for c in all_of):
        raise ValueError("all_of needs at least one Event condition")
    if sum(c.kind != "Event" for c in all_of) > 1:
        raise ValueError(
            "all_of takes at most one status condition — an object has one status at a time"
        )
    if any(c.kind == "Event" for c in none_of):
        raise ValueError(
            "none_of takes Pod/Node status conditions only — not having seen an event is not "
            "evidence that it did not happen"
        )
    kinds = {str(c.involved_kind) if c.kind == "Event" else c.kind for c in (*all_of, *none_of)}
    if len(kinds) != 1:
        raise ValueError(
            f"every condition must be about the same kind of object, got {sorted(kinds)}"
        )

    try:
        window = int(raw.get("window_seconds") or 0)
    except (TypeError, ValueError):
        window = 0
    if window <= 0:
        raise ValueError("window_seconds must be a positive number of seconds")
    return Composite(all_of, none_of, window, kinds.pop())


@dataclass(frozen=True)
class Due:
    """A composite that is to fire now."""
    namespace: str
    name: str
    armed_at: float
    evidence: str


@dataclass
class _ObjectState:
    status: str = ""                      # "" = no status known
    status_evidence: str = ""
    events: dict[int, tuple[float, str]] = field(default_factory=dict)  # all_of index → last match
    armed_at: float | None = None
    fired: bool = False
    last_true: float = 0.0
    status_kind: str = ""                 # the observation kind `status` came from
    unconfirmed: tuple[str, str] | None = None   # the dropped watch not yet seen again


@dataclass
class CompositeTracker:
    """Per-object state of the composite detectors of one detector set."""
    refire_ttl: float     # a fired episode whose events lapsed ends after this long
    _states: dict[tuple[str, str, str], _ObjectState] = field(default_factory=dict)

    def observe(
        self, det: DetectBlock, obs: Observation, summarise: Callable[[Observation], str]
    ) -> Due | None:
        composite = det.composite
        assert composite is not None
        # A Node has no namespace, whatever the Event about it is filed under.
        namespace = CLUSTER_SCOPE if composite.object_kind == "Node" else obs.namespace
        key = (det.playbook, namespace, obs.name)

        if _STATUS_OBSERVATIONS.get(obs.kind) == composite.object_kind:
            if obs.fields.get("watch_type") == "DELETED":
                self._states.pop(key, None)
                return None
            if not any(c.kind != "Event" for c in (*composite.all_of, *composite.none_of)):
                return None
            state = self._states.setdefault(key, _ObjectState())
            state.unconfirmed = None
            state.status_kind = obs.kind
            state.status = obs.fields.get("status", "")
            state.status_evidence = summarise(obs)
        elif obs.kind == "event" and obs.fields.get("involved_kind") == composite.object_kind:
            hits = [i for i, c in enumerate(composite.all_of) if c.matches(obs)]
            if not hits:
                return None
            state = self._states.setdefault(key, _ObjectState())
            evidence = summarise(obs)
            happened = obs.ts if obs.event_time is None else obs.event_time
            for i in hits:
                seen = state.events.get(i)
                if seen is None or happened >= seen[0]:     # a replay must not age a newer match
                    state.events[i] = (happened, evidence)
        else:
            return None
        return self._evaluate(det, key, state, obs.ts)

    def forget_status(self, scope: tuple[str, str]) -> None:
        """The watch for `(observation kind, namespace or "")` dropped: those statuses are old."""
        kind, namespace = scope
        for key, state in self._states.items():
            if state.status_kind == kind and namespace in ("", key[1]):
                state.status = state.status_evidence = ""
                state.unconfirmed = scope

    def drop_unconfirmed(self, scopes: set[tuple[str, str]]) -> None:
        """Forget objects the relisted watches of `scopes` did not bring back."""
        for key, state in list(self._states.items()):
            if state.unconfirmed in scopes:
                del self._states[key]

    def tick(self, detectors: tuple[DetectBlock, ...], now: float) -> list[tuple[DetectBlock, Due]]:
        """Fire what has outlasted its debounce; let windows lapse; drop empty state."""
        by_name = {d.playbook: d for d in detectors if d.composite is not None}
        due: list[tuple[DetectBlock, Due]] = []
        for key, state in list(self._states.items()):
            det = by_name.get(key[0])
            if det is None or det.composite is None:
                del self._states[key]
                continue
            found = self._evaluate(det, key, state, now)
            if found is not None:
                due.append((det, found))
            window = det.composite.window_seconds
            if (not state.status and not state.fired
                    and all(now - ts > window for ts, _ in state.events.values())):
                del self._states[key]
        return due

    def _evaluate(
        self, det: DetectBlock, key: tuple[str, str, str], state: _ObjectState, now: float
    ) -> Due | None:
        composite = det.composite
        assert composite is not None
        evidence: list[str] = []
        satisfied = True
        contradicted = False      # a KNOWN status rules the combination out
        # A Pod on an unreachable node reads `Unknown` too: nobody can say what state it is in.
        unknown = state.status.startswith("Unknown")
        known = bool(state.status) and not unknown
        for i, condition in enumerate(composite.all_of):
            if condition.kind == "Event":
                seen = state.events.get(i)
                if seen is None or now - seen[0] > composite.window_seconds:
                    satisfied = False
                else:
                    evidence.append(seen[1])
            elif state.status and _status_matches(condition, state.status):
                evidence.append(state.status_evidence)
            else:
                satisfied = False
                contradicted = contradicted or known
        for condition in composite.none_of:
            if state.status and _status_matches(condition, state.status):
                satisfied = False
                contradicted = True
            elif not known:
                satisfied = False                 # unknown is not "absent"
            else:
                evidence.append(state.status_evidence)

        if not satisfied:
            if contradicted or (state.fired and now - state.last_true > self.refire_ttl):
                state.fired = False
            if not state.fired:
                state.armed_at = None             # debounce counts continuous truth only
            return None
        if state.armed_at is None:
            state.armed_at = now
        state.last_true = now
        if state.fired or now - state.armed_at < det.debounce_seconds:
            return None
        state.fired = True
        return Due(key[1], key[2], state.armed_at, " AND ".join(dict.fromkeys(evidence)))


def _status_matches(condition: WatchPredicate, status: str) -> bool:
    return bool(condition.status_regex and condition.status_regex.search(status))
