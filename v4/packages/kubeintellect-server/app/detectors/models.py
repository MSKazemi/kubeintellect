"""Detector predicate and Finding models (playbook schema v2, ADR-006)."""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.utils.logger import get_logger

if TYPE_CHECKING:
    from app.detectors.composite import Composite

logger = get_logger(__name__)

#: The `detect:` keys something actually EVALUATES: `DetectorEngine.process()` matches
#: `watch_predicates`, the predictive tick evaluates `trend_predicates`, and the PromQL tick
#: evaluates `promql` (#20, `DetectorEngine.evaluate_promql`). One tuple, read by the engine's
#: loader and by the NL-authoring gate, so the two cannot disagree about what can fire.
#:
#: `promql` and `trend_predicates` are evaluated only where their loop runs
#: (`PROMQL_DETECTION_ENABLED` / `PREDICTIVE_DETECTION_ENABLED`). That is a fact about the
#: deployment, not the block, so it is checked where the deployment is known:
#: `authoring.deployment_errors`, `engine.load_detectors` and `engine.load_db_detectors`.
EVALUATED_PREDICATE_KEYS = ("watch_predicates", "trend_predicates", "promql")


@dataclass(frozen=True)
class WatchPredicate:
    """One machine-checkable condition over the observation stream.

    kind "Pod"   — status_regex matched against the computed STATUS column.
    kind "Event" — reason/message regexes matched against Warning events;
                   involved_kind optionally narrows the involved object.
    kind "Node"  — status_regex matched against the node condition summary.
    """
    kind: str
    status_regex: re.Pattern | None = None
    reason_regex: re.Pattern | None = None
    message_regex: re.Pattern | None = None
    involved_kind: str | None = None

    def matches(self, obs) -> bool:
        if self.kind == "Pod" and obs.kind == "pod_status":
            return bool(self.status_regex and self.status_regex.search(obs.fields.get("status", "")))
        if self.kind == "Node" and obs.kind == "node_status":
            return bool(self.status_regex and self.status_regex.search(obs.fields.get("status", "")))
        if self.kind == "Event" and obs.kind == "event":
            if obs.fields.get("event_type") and obs.fields["event_type"] != "Warning":
                return False
            if self.involved_kind and obs.fields.get("involved_kind") != self.involved_kind:
                return False
            reason_ok = bool(
                self.reason_regex is None
                or self.reason_regex.search(obs.fields.get("reason", ""))
            )
            message_ok = bool(
                self.message_regex is None
                or self.message_regex.search(obs.fields.get("message", ""))
            )
            # Both present → both must match (the predicates doc relies on
            # message co-conditions to narrow broad reasons like "Failed").
            return reason_ok and message_ok
        return False


@dataclass(frozen=True)
class TrendPredicate:
    """A forecast condition (ADR-010): project a metric toward a threshold.

    Evaluated deterministically (least-squares slope over range PromQL, zero
    tokens). Fires a `severity="predicted"` Finding when the projected
    threshold-crossing ETA is within `fire_if_eta_within_minutes` and the fit is
    non-noisy (`r2 >= min_r2`).
    """
    metric: str                              # range PromQL — one scalar per series over time
    threshold: float                         # the ceiling/floor the metric approaches
    window_minutes: int = 30                 # lookback for the regression
    projection_horizon_minutes: int = 120    # don't trust extrapolation beyond this
    fire_if_eta_within_minutes: int = 30     # fire when projected crossing <= this
    direction: str = "rising"                # rising | falling
    min_r2: float = 0.5                      # ignore noisy/flat series
    object_label: str | None = None          # which series label is the object (default: pod/pvc/node)


@dataclass(frozen=True)
class DetectBlock:
    """The compiled `detect:` block of one playbook."""
    playbook: str
    watch_predicates: tuple[WatchPredicate, ...] = ()
    promql: tuple[str, ...] = ()
    debounce_seconds: int = 0
    trend_predicates: tuple[TrendPredicate, ...] = ()
    #: Predicates the loader REFUSED, with the reason, for a block that still has live ones.
    #:
    #: A detector with one dead predicate and one live predicate is not a dead detector, and
    #: dropping the whole row for the dead half removes real coverage — on the F3 soak that
    #: would have removed a Pod predicate matching every healthy `Running` pod, which is a
    #: false-positive source, so refusing the row would have moved the measured false-positive
    #: rate toward the pre-registered direction by deleting evidence. Empty for every block
    #: compiled from a playbook file; only `load_db_detectors` ever fills it.
    dropped_predicates: tuple[str, ...] = ()
    #: Predicates that are LIVE and match a healthy object, with the reason. These are not
    #: dropped: a detector firing on every healthy pod is the evidence that the detector is
    #: wrong, and deleting it at load would improve the measured false-positive rate by removing
    #: the rows that falsify it — the exact mistake the round-two liveness gate made. The
    #: authoring and review gates refuse them; the engine reports them.
    #: Empty for every block compiled from a playbook file; only `load_db_detectors` fills it.
    fires_on_healthy: tuple[str, ...] = ()
    #: Set for an `all_of`/`none_of` block (#21), which then carries no other predicate.
    composite: Composite | None = None


@dataclass
class Finding:
    """A detector firing — produced with zero LLM tokens."""
    playbook: str
    cluster_id: str
    namespace: str
    object_name: str
    evidence: str                 # one-line summary of the triggering observation
    id: str = field(default_factory=lambda: f"fnd-{uuid.uuid4().hex[:12]}")
    first_seen: float = field(default_factory=time.time)
    fired_at: float = field(default_factory=time.time)
    source: str = "watch"         # watch | trend | promql | shadow
    severity: str = "warning"     # warning (realized) | predicted (anticipatory)
    eta_minutes: float | None = None   # for predicted findings: projected time-to-failure

    def to_dict(self) -> dict:
        return {
            "type": "finding",
            "id": self.id,
            "playbook": self.playbook,
            "cluster_id": self.cluster_id,
            "namespace": self.namespace,
            "object": self.object_name,
            "evidence": self.evidence,
            "first_seen": self.first_seen,
            "fired_at": self.fired_at,
            "source": self.source,
            "severity": self.severity,
            "eta_minutes": self.eta_minutes,
        }


def parse_detect_block(playbook_name: str, raw: dict | None) -> DetectBlock | None:
    """Parse a playbook's `detect:` mapping. None/missing → not compiled (LLM-only)."""
    if not isinstance(raw, dict):
        return None

    composite = None
    if "all_of" in raw or "none_of" in raw:
        from app.detectors.composite import parse_composite   # imports this module

        try:
            composite = parse_composite(raw)
        except ValueError as exc:
            logger.warning("detector %r not loaded: %s", playbook_name, exc)
            return None

    def _compile(pattern: str | None) -> re.Pattern | None:
        return re.compile(pattern) if pattern else None

    predicates = []
    for entry in raw.get("watch_predicates") or []:
        if not isinstance(entry, dict) or not entry.get("kind"):
            continue
        predicates.append(
            WatchPredicate(
                kind=str(entry["kind"]),
                status_regex=_compile(entry.get("status_regex")),
                reason_regex=_compile(entry.get("reason_regex")),
                message_regex=_compile(entry.get("message_regex")),
                involved_kind=entry.get("involved_kind"),
            )
        )
    promql = tuple(str(q) for q in (raw.get("promql") or []))

    def _cfg(entry: dict, key: str, default, cast, valid, why: str):
        """One trend-predicate knob, distinguishing *absent* from *explicitly set to zero*.

        `entry.get(key) or default` cannot tell those apart, and the consequences run opposite
        ways. `min_r2: 0` deliberately disables the fit-quality gate (`engine.project_eta` does
        `if r2 < min_r2`), so silently restoring 0.5 makes a detector quieter than its author
        wrote it — a false negative nobody notices. The three interval knobs go the other way:
        the engine turns 0 into a predicate that can never fire, which is the dead-detector trap
        the loaders refuse to ship elsewhere. So zero is honoured where it
        means something and rejected *out loud* where it means a no-op — never swapped in silence.
        """
        if key not in entry or entry[key] is None:
            return default
        try:
            value = cast(entry[key])
        except (TypeError, ValueError):
            logger.warning(
                "detector %r: %s=%r is not a number — using the default %r",
                playbook_name, key, entry[key], default,
            )
            return default
        if not valid(value):
            logger.warning(
                "detector %r: %s=%r is invalid (%s) — using the default %r instead. The "
                "detector that loads is NOT the one that was written.",
                playbook_name, key, value, why, default,
            )
            return default
        return value

    trends = []
    for entry in raw.get("trend_predicates") or []:
        if not isinstance(entry, dict) or not entry.get("metric") or "threshold" not in entry:
            continue
        trends.append(
            TrendPredicate(
                metric=str(entry["metric"]),
                threshold=float(entry["threshold"]),
                window_minutes=_cfg(
                    entry, "window_minutes", 30, int, lambda v: v > 0,
                    "a window of zero minutes or less collects no samples to fit"),
                projection_horizon_minutes=_cfg(
                    entry, "projection_horizon_minutes", 120, int, lambda v: v > 0,
                    "no projected ETA can fall inside a horizon of zero"),
                fire_if_eta_within_minutes=_cfg(
                    entry, "fire_if_eta_within_minutes", 30, int, lambda v: v > 0,
                    "the engine already drops an ETA of zero or less, so this can never fire"),
                direction=str(entry.get("direction") or "rising"),
                # 0.0 is a real setting here: "fire regardless of fit quality".
                min_r2=_cfg(
                    entry, "min_r2", 0.5, float, lambda v: 0.0 <= v <= 1.0,
                    "r² only ever falls in [0, 1]"),
                object_label=entry.get("object_label"),
            )
        )

    # ``promql`` is evaluated since #20 — by `DetectorEngine.evaluate_promql`, on its own loop,
    # and only where `PROMQL_DETECTION_ENABLED` is on. Until then it was declarative only (no
    # code path read `DetectBlock.promql`, verified 2026-08-20), and a promql-only block was
    # refused here because it would have loaded and never fired. It is now a predicate like
    # the other two, so it makes a block valid on its own; whether THIS deployment evaluates it
    # is decided by the loaders (`engine.load_detectors`, `engine.load_db_detectors`), which
    # know the settings and refuse to load a block whose every predicate is unevaluated.
    #
    # The 19 `promql:` queries in the shipped playbooks all sit alongside real
    # `watch_predicates`, so with PromQL detection off every shipped detector still fires
    # exactly as before; with it on, those queries add metric-side coverage.
    if not predicates and not trends and not promql and composite is None:
        return None
    return DetectBlock(
        playbook=playbook_name,
        watch_predicates=tuple(predicates),
        promql=promql,
        # 0 is the documented default ("fires immediately"); negative would make the
        # comparison in DetectorEngine always true, i.e. no debounce at all, silently.
        debounce_seconds=_cfg(
            raw, "debounce_seconds", 0, int, lambda v: v >= 0,
            "a negative debounce disables debouncing entirely rather than shortening it"),
        trend_predicates=tuple(trends),
        composite=composite,
    )
