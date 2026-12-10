"""Detector engine — evaluates compiled predicates against the observation stream.

Semantics (per design/v4/detector-predicates.md):

- **Debounce**: a matching observation *arms* the (playbook, namespace, object)
  key; the detector fires only if the condition is still armed after
  debounce_seconds (debounce 0 → fires immediately).
- **Transition dedup**: a fired key does not re-fire while the condition
  persists. A pod_status observation that *stops* matching clears the key
  (state transition), allowing a future re-fire. Event-armed keys clear after
  a TTL without new matches (events are discrete — there is no "recovered"
  event to observe).
- **Nodes**: a node still matching stays held, however quiet the stream, so a relist does not
  re-fire it. A key an Event armed is cleared only by a fully healthy node; `Unknown` clears
  nothing.
- **Composite blocks** (#21, `composite.py`): `all_of` / `none_of` / `window_seconds` over
  one object's watch observations. A status nobody has observed satisfies nothing, under
  AND or NOT.
- **Watch gaps**: when a Pod or Node watch drops, what it said is old. Composite statuses become
  unknown, and a key a status armed does not fire on the clock until that object is seen again.
  An object not seen `_RELIST_SETTLE` seconds after the watch started delivering again was
  deleted in the gap: its state is dropped. A watch that delivers nothing proves nothing.
- **Zero tokens**: nothing in this module calls an LLM. Firings become
  Findings: an in-memory ring (served by /v1/findings) plus a flight-recorder
  entry under episode "findings:<cluster_id>".
- **PromQL predicates** (#20, `evaluate_promql`): each instant query runs on its
  own interval; every element of the result vector is a match for the object its
  labels name — Prometheus alerting-rule semantics. A key arms on the first
  evaluation that returns it, fires on the first evaluation at least
  debounce_seconds later, and clears on the first *complete* evaluation that no
  longer returns it. A query that could not run settles nothing: the engine
  reports itself `promql: blind`, which is never "nothing fired".
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from app.core.config import settings
from app.db import flight_recorder
from app.detectors.composite import CompositeTracker, Due
from app.detectors.models import EVALUATED_PREDICATE_KEYS, DetectBlock, Finding, TrendPredicate
from app.sensorium.observations import CLUSTER_SCOPE, WATCH_GAP, Observation
from app.tools.prometheus_tool import query_prometheus_series, query_prometheus_vector
from app.utils.logger import get_logger
from app.utils.redact import redact_secrets

logger = get_logger(__name__)

_EVENT_ARM_TTL = 600.0   # seconds an event-armed key survives without a new match
_TICK_INTERVAL = 1.0
_RELIST_SETTLE = 60.0    # how long a reconnected watch has to list the objects that still exist
_TREND_INTERVAL = 60.0       # range queries are expensive — poll once a minute
_PROMQL_INTERVAL = 30.0      # instant queries; overridden by PROMQL_DETECTION_INTERVAL_SECONDS
_PROMQL_MIN_INTERVAL = 5.0   # floor: a 0 or negative setting must not become a hot loop

# Labels that name the object a PromQL series is about, most specific first. Wider than
# `_series_target`'s list (trend predicates), because the shipped instant queries are about
# Deployments, Jobs, HPAs, Services and quotas too, and a series none of these name must not
# collapse into one "unknown" key with every other such series — see `_promql_target`.
_PROMQL_OBJECT_LABELS = (
    "pod", "persistentvolumeclaim", "node", "deployment", "statefulset", "daemonset",
    "job_name", "cronjob", "horizontalpodautoscaler", "service", "endpoint", "resourcequota",
    "container", "instance",
)
# A query about node metrics, for a result whose metric name a function or arithmetic dropped.
_NODE_METRIC_IN_QUERY = re.compile(r"\bkube_node_|\bnode_[a-z0-9_]+\s*[{\[]")
_PREDICTED_REFIRE_TTL = 1800.0   # don't re-emit the same prediction within this window

_FINDINGS_RING_SIZE = 500


@dataclass
class _KeyState:
    armed_at: float
    last_match: float
    fired: bool = False
    evidence: str = ""
    source: str = "watch"
    held: bool = False        # a node status matches right now: the level does not expire
    level: str = ""           # the status observation kind that matched; "" = only Events did
    unconfirmed: tuple[str, str] | None = None   # the dropped watch not yet seen again


@dataclass
class DetectorEngine:
    detectors: tuple[DetectBlock, ...]
    cluster_id: str = "unknown"
    # Called with each Finding as it fires (sync, must not raise) — the
    # watchtower subscribes here (ADR-003).
    on_finding: Callable[[Finding], None] | None = None
    # Shadow detectors (ADR-012): NL-authored / unpromoted candidates. They are
    # evaluated for precision but NEVER reach on_finding (the watchtower).
    shadow_detectors: tuple[DetectBlock, ...] = ()
    findings: deque = field(default_factory=lambda: deque(maxlen=_FINDINGS_RING_SIZE))
    shadow_findings: deque = field(default_factory=lambda: deque(maxlen=_FINDINGS_RING_SIZE))
    _states: dict[tuple[str, str, str], _KeyState] = field(default_factory=dict)
    _shadow_states: dict[tuple[str, str, str], _KeyState] = field(default_factory=dict)
    _predicted_fired: dict[tuple[str, str, str], float] = field(default_factory=dict)
    _shadow_predicted_fired: dict[tuple[str, str, str], float] = field(default_factory=dict)
    _composites: CompositeTracker = field(
        default_factory=lambda: CompositeTracker(_EVENT_ARM_TTL))
    _shadow_composites: CompositeTracker = field(
        default_factory=lambda: CompositeTracker(_EVENT_ARM_TTL))
    _tick_task: asyncio.Task | None = None
    # Dropped watch scope → when it first delivered again (None: it has not).
    _relisted: dict[tuple[str, str], float | None] = field(default_factory=dict)
    # Predictive-detection visibility (ADR-010). None ⇒ the last trend sweep reached Prometheus.
    # Set ⇒ it did not, and every "no prediction" since then is an absence of evidence, not
    # evidence of absence. Surfaced by GET /v1/findings as `predictive: blind`.
    trend_blind_since: float | None = None
    last_trend_error: str | None = None
    # PromQL-detection visibility (#20), same contract as the two fields above but stricter:
    # blind as soon as ANY query in the last sweep could not run, because that detector's
    # silence is then not evidence. `promql_last_sweep_at` is None until a sweep has finished,
    # so "has not looked yet" is distinguishable from "looked and found nothing".
    promql_blind_since: float | None = None
    last_promql_error: str | None = None
    promql_last_sweep_at: float | None = None

    # ── Stream input ──────────────────────────────────────────────────────────

    def process(self, obs: Observation) -> list[Finding]:
        """Feed one observation; returns any findings fired synchronously."""
        if obs.kind == WATCH_GAP:
            self._watch_lost(obs)
            return []
        now = obs.ts
        if self._relisted and obs.kind in ("pod_status", "node_status"):
            for scope, since in self._relisted.items():
                if since is None and scope[0] == obs.kind and scope[1] in ("", obs.namespace):
                    self._relisted[scope] = now
        fired: list[Finding] = []
        deleted = _is_deletion(obs)
        for det in self.detectors:
            if det.composite is not None:
                due = self._composites.observe(det, obs, _summarise)
                if due is not None:
                    fired.append(self._fire_composite(det, due))
                continue
            key = (det.playbook, obs.namespace, obs.name)
            matched = any(p.matches(obs) for p in det.watch_predicates)
            state = self._states.get(key)
            if state is not None and obs.kind == state.level:
                state.unconfirmed = None

            if deleted:
                # A DELETED watch event proves the object is gone — its
                # condition can no longer be pending/stuck. Disarm any armed key
                # so a *normal* termination (Terminating → removed within the
                # grace period, whose final DELETED object still computes
                # status=Terminating and therefore still "matches") never fires.
                # A genuinely stuck pod is never DELETED, so it still fires on
                # debounce. This is the fix for the churn false-positives.
                if state is not None and any(
                    p.kind in ("Pod", "Node") for p in det.watch_predicates
                ):
                    del self._states[key]
                continue
            if matched:
                if state is None:
                    state = _KeyState(armed_at=now, last_match=now, evidence=_summarise(obs))
                    self._states[key] = state
                else:
                    state.last_match = now
                state.held = state.held or obs.kind == "node_status"
                if obs.kind in ("pod_status", "node_status"):
                    state.level = obs.kind
                if not state.fired and now - state.armed_at >= det.debounce_seconds:
                    fired.append(self._fire(det, obs.namespace, obs.name, state))
            elif state is not None and _clears(state, obs):
                # Contradicting steady-state signal — the condition cleared.
                # (Only pod/node status observations are continuous; a
                # non-matching *event* says nothing about recovery.)
                if any(p.kind in ("Pod", "Node") for p in det.watch_predicates):
                    del self._states[key]
        if self.shadow_detectors:
            self._process_shadow(obs)
        return fired

    def _process_shadow(self, obs: Observation) -> None:
        """Evaluate shadow detectors — fire into the candidate buffer ONLY.

        The safety boundary of ADR-012: a shadow detector accrues precision but
        the watchtower callback (on_finding) is never invoked for it.
        """
        now = obs.ts
        deleted = _is_deletion(obs)
        for det in self.shadow_detectors:
            if det.composite is not None:
                due = self._shadow_composites.observe(det, obs, _summarise)
                if due is not None:
                    self._fire_composite(det, due, shadow=True)
                continue
            key = (det.playbook, obs.namespace, obs.name)
            matched = any(p.matches(obs) for p in det.watch_predicates)
            state = self._shadow_states.get(key)
            if state is not None and obs.kind == state.level:
                state.unconfirmed = None
            if deleted:
                if state is not None and any(
                    p.kind in ("Pod", "Node") for p in det.watch_predicates
                ):
                    del self._shadow_states[key]
                continue
            if matched:
                if state is None:
                    state = _KeyState(armed_at=now, last_match=now, evidence=_summarise(obs))
                    self._shadow_states[key] = state
                else:
                    state.last_match = now
                state.held = state.held or obs.kind == "node_status"
                if obs.kind in ("pod_status", "node_status"):
                    state.level = obs.kind
                if not state.fired and now - state.armed_at >= det.debounce_seconds:
                    self._emit_shadow(det, obs.namespace, obs.name, state)
            elif state is not None and _clears(state, obs):
                if any(p.kind in ("Pod", "Node") for p in det.watch_predicates):
                    del self._shadow_states[key]

    def _watch_lost(self, obs: Observation) -> None:
        """A status watch dropped: what it last said is no longer what the cluster is."""
        scope = (obs.fields.get("resource_kind", ""), obs.namespace)
        kind, namespace = scope
        for states in (self._states, self._shadow_states):
            for key, state in states.items():
                if state.level == kind and namespace in ("", key[1]):
                    state.unconfirmed = scope
        self._composites.forget_status(scope)
        self._shadow_composites.forget_status(scope)
        self._relisted[scope] = None

    def _expire_unlisted(self, now: float) -> None:
        """Drop the state of objects deleted while their watch was disconnected."""
        gone = {scope for scope, since in self._relisted.items()
                if since is not None and now - since > _RELIST_SETTLE}
        if not gone:
            return
        for states in (self._states, self._shadow_states):
            for key, state in list(states.items()):
                # A PromQL-armed key is settled by its own queries, not by the watch.
                if state.unconfirmed in gone and state.source != "promql":
                    del states[key]
        self._composites.drop_unconfirmed(gone)
        self._shadow_composites.drop_unconfirmed(gone)
        for scope in gone:
            del self._relisted[scope]

    def _emit_shadow(self, det: DetectBlock, namespace: str, name: str, state: _KeyState) -> Finding:
        state.fired = True
        return self._publish_shadow(
            Finding(
                playbook=det.playbook,
                cluster_id=self.cluster_id,
                namespace=namespace,
                object_name=name,
                evidence=state.evidence,
                first_seen=state.armed_at,
                source="shadow",
            )
        )

    def _publish_shadow(self, finding: Finding) -> Finding:
        """Shadow publish path: shadow ring + shadow flight-recorder episode, nothing else."""
        self.shadow_findings.append(finding)
        flight_recorder.record(
            f"shadow-findings:{self.cluster_id}", "finding", finding.to_dict()
        )
        logger.info(
            f"shadow_detector_fired playbook={finding.playbook} ns={finding.namespace}"
            f" object={finding.object_name} evidence={finding.evidence[:120]!r}"
        )
        # Deliberately NEVER calls self.on_finding — shadow detectors cannot act.
        return finding

    def tick(self, now: float | None = None) -> list[Finding]:
        """Fire armed-and-debounced keys; expire stale event arms."""
        now = now if now is not None else time.time()
        self._expire_unlisted(now)
        fired: list[Finding] = []
        for key, state in list(self._states.items()):
            playbook, namespace, name = key
            det = self._by_name(playbook)
            if det is None:
                del self._states[key]
                continue
            if state.source == "promql":
                # A PromQL-armed key fires only from `evaluate_promql`, which re-confirms the
                # condition first; firing it here on the clock would fire on a condition last
                # seen up to one interval ago. Only stale-key cleanup applies.
                if now - state.last_match > _EVENT_ARM_TTL:
                    del self._states[key]
                continue
            if (not state.fired and state.unconfirmed is None
                    and now - state.armed_at >= det.debounce_seconds):
                fired.append(self._fire(det, namespace, name, state))
            elif state.fired and not state.held and now - state.last_match > _EVENT_ARM_TTL:
                del self._states[key]  # stale — allow future re-fire
        for det, due in self._composites.tick(self.detectors, now):
            fired.append(self._fire_composite(det, due))
        for det, due in self._shadow_composites.tick(self.shadow_detectors, now):
            self._fire_composite(det, due, shadow=True)
        return fired

    # ── Internals ─────────────────────────────────────────────────────────────

    def _by_name(self, playbook: str) -> DetectBlock | None:
        for det in self.detectors:
            if det.playbook == playbook:
                return det
        return None

    def _fire(self, det: DetectBlock, namespace: str, name: str, state: _KeyState) -> Finding:
        state.fired = True
        finding = Finding(
            playbook=det.playbook,
            cluster_id=self.cluster_id,
            namespace=namespace,
            object_name=name,
            evidence=state.evidence,
            first_seen=state.armed_at,
            source=state.source,
        )
        return self._emit(finding)

    def _fire_composite(self, det: DetectBlock, due: Due, shadow: bool = False) -> Finding:
        finding = Finding(
            playbook=det.playbook,
            cluster_id=self.cluster_id,
            namespace=due.namespace,
            object_name=due.name,
            evidence=due.evidence,
            first_seen=due.armed_at,
            source="shadow" if shadow else "watch",
        )
        return self._publish_shadow(finding) if shadow else self._emit(finding)

    def _emit(self, finding: Finding) -> Finding:
        """Common publish path: ring + flight recorder + watchtower callback."""
        self.findings.append(finding)
        flight_recorder.record(
            f"findings:{self.cluster_id}", "finding", finding.to_dict()
        )
        logger.info(
            f"detector_fired playbook={finding.playbook} ns={finding.namespace}"
            f" object={finding.object_name} severity={finding.severity}"
            f" evidence={finding.evidence[:120]!r}"
        )
        if self.on_finding is not None:
            try:
                self.on_finding(finding)
            except Exception as exc:
                logger.warning(f"on_finding callback error: {exc}")
        return finding

    # ── Anticipatory / predictive detection (ADR-010) ──────────────────────────

    async def evaluate_trends(self, now: float | None = None) -> list[Finding]:
        """Project each trend predicate's metric and fire `predicted` findings.

        Zero-token: the only work is a range PromQL fetch + a least-squares slope.
        Fail-open: a Prometheus outage or malformed series yields no findings, never an
        exception. Predicted findings are capped at A1 in the watchtower.

        Fail-open, but **not fail-silent**. A layer whose entire job is to warn before a failure
        is worthless if it stops warning without saying so, and that is what happened: the
        outage arrived as the discarded half of a tuple, so `trend_blind_since` /
        `last_trend_error` now hold it and `GET /v1/findings` reports `predictive: blind`.

        Returns the ACTIVE findings fired. Shadow detectors (ADR-012) are projected in the same
        sweep and fire into the shadow buffer only, never the watchtower — exactly as
        `_process_shadow` and `evaluate_promql` treat them. They were skipped until 2026-10-02,
        while the shadow-findings `watching` field reported a trend-only shadow detector as
        "evaluated on the predictive interval": its zero firings meant "never asked", and the
        NL compiler is told to express a metric condition as a trend predicate ALONE.

        Blindness is decided per sweep, like `evaluate_promql`: ANY query that could not run
        leaves the sweep blind. It used to be decided per query, so a later success reset an
        earlier failure — harmless while one Prometheus answered every query alike, wrong once
        the shadow queries run after the active ones and can mask an active detector's outage.
        """
        now = now if now is not None else time.time()
        fired: list[Finding] = []
        first_error: str | None = None
        for det, shadow in ([(d, False) for d in self.detectors]
                            + [(d, True) for d in self.shadow_detectors]):
            for tp in det.trend_predicates:
                try:
                    series, query_error = await asyncio.to_thread(
                        query_prometheus_series, tp.metric, tp.window_minutes
                    )
                except Exception as exc:
                    query_error, series = str(exc), []
                if query_error is not None:
                    # Not "nothing is trending" — "nobody asked". `_query_raw` never raises, so
                    # the exception handler above could not see a Prometheus outage at all: the
                    # error came back as the discarded half of a tuple, the loop saw `[]`, and
                    # the predictive layer went silent with no finding and no log line.
                    first_error = first_error or query_error
                    logger.warning(
                        f"trend_query_unavailable playbook={det.playbook} "
                        f"metric={tp.metric[:80]!r}: {query_error}"
                    )
                    continue
                for s in series or []:
                    finding = self._project_series(det, tp, s, now, shadow)
                    if finding is not None and not shadow:
                        fired.append(finding)
        if first_error is not None:
            self.trend_blind_since = self.trend_blind_since or now
            self.last_trend_error = first_error
        else:
            self.trend_blind_since = None
            self.last_trend_error = None
        return fired

    def _project_series(
        self, det: DetectBlock, tp: TrendPredicate, series: dict, now: float,
        shadow: bool = False,
    ) -> Finding | None:
        samples = _extract_samples(series)
        if len(samples) < 3:
            return None
        eta_s, _r2 = project_eta(samples, tp.threshold, tp.direction, tp.min_r2)
        if eta_s is None:
            return None
        eta_min = eta_s / 60.0
        if eta_min <= 0 or eta_min > tp.projection_horizon_minutes:
            return None
        if eta_min > tp.fire_if_eta_within_minutes:
            return None
        namespace, name = _series_target(series, tp.object_label, tp.metric)
        key = (det.playbook, namespace, name)
        refired = self._shadow_predicted_fired if shadow else self._predicted_fired
        last = refired.get(key)
        if last is not None and now - last < _PREDICTED_REFIRE_TTL:
            return None
        refired[key] = now
        evidence = (
            f"predicted {det.playbook}: {tp.metric[:80]} {tp.direction} toward "
            f"{tp.threshold} — crossing in ~{eta_min:.0f}m"
        )
        finding = Finding(
            playbook=det.playbook,
            cluster_id=self.cluster_id,
            namespace=namespace,
            object_name=name,
            evidence=evidence,
            first_seen=now,
            fired_at=now,
            source="shadow" if shadow else "trend",
            severity="predicted",
            eta_minutes=round(eta_min, 1),
        )
        # A shadow prediction reaches the shadow buffer only — never `_emit`, which is the path
        # to the watchtower (ADR-012).
        return self._publish_shadow(finding) if shadow else self._emit(finding)

    async def run(self) -> None:
        """Background tick loop (debounce expiry + stale-arm cleanup)."""
        while True:
            await asyncio.sleep(_TICK_INTERVAL)
            try:
                self.tick()
            except Exception as exc:
                logger.warning(f"detector_tick_error: {exc}")

    async def run_trends(self, interval: float = _TREND_INTERVAL) -> None:
        """Background trend-projection loop (ADR-010); separate from the 1s tick."""
        while True:
            await asyncio.sleep(interval)
            try:
                await self.evaluate_trends()
            except Exception as exc:
                logger.warning(f"detector_trend_error: {exc}")

    # ── Instant PromQL predicates (#20) ─────────────────────────────────────────

    async def evaluate_promql(self, now: float | None = None) -> list[Finding]:
        """Run every `promql:` query of every loaded detector once; fire what is due.

        Returns the ACTIVE findings fired. Shadow detectors (ADR-012) are evaluated in the same
        sweep — an NL-authored detector is only ever shadow until promoted, so skipping them
        would stage a candidate whose zero firings mean "never asked" — and fire into the shadow
        buffer only, never the watchtower.

        Semantics, per detector (all of its queries together):

        * every element of each query's result vector is a match for `(playbook, namespace,
          object)` read off its labels (`_promql_target`);
        * a match arms the key, or refreshes it; the key fires on the first evaluation at which
          it has been armed for `debounce_seconds` (so the effective debounce is rounded up to
          the evaluation interval; 0 fires on the first evaluation that sees it);
        * a fired key does not re-fire while it keeps matching (transition dedup, as for watch
          predicates — the key is shared with them, so a pod both arms fire for fires once);
        * a PromQL-armed key that NO query of the detector returns any more is cleared — but
          only after a sweep in which every one of that detector's queries ran. A query that
          failed proves nothing about absence, so it clears nothing and fires nothing.

        Never raises. A failed query (unconfigured, unreachable, timeout, HTTP/PromQL error, or
        a result that is not an instant vector) sets `promql_blind_since` / `last_promql_error`,
        which `GET /v1/findings` reports as `promql: blind` — the error state, never a quiet
        zero. The reason is redacted before it is stored or logged.
        """
        now = now if now is not None else time.time()
        fired: list[Finding] = []
        failures: list[str] = []
        total = 0
        for det, shadow in ([(d, False) for d in self.detectors]
                            + [(d, True) for d in self.shadow_detectors]):
            if not det.promql:
                continue
            matched: dict[tuple[str, str], str] = {}
            complete = True
            for query in det.promql:
                total += 1
                try:
                    series, error = await asyncio.to_thread(query_prometheus_vector, query)
                except Exception as exc:   # the reader never raises; this is belt and braces
                    series, error = [], f"{type(exc).__name__}: {exc}"
                if error is not None:
                    complete = False
                    reason = redact_secrets(str(error), max_chars=300)
                    failures.append(f"{det.playbook}: {reason}")
                    logger.warning(
                        f"promql_query_unavailable playbook={det.playbook} "
                        f"query={query[:80]!r}: {reason}"
                    )
                    continue
                for s in series:
                    matched.setdefault(_promql_target(s, query), _promql_evidence(query, s))
            fired += self._settle_promql(det, matched, complete, now, shadow)

        self.promql_last_sweep_at = now
        if failures:
            self.promql_blind_since = self.promql_blind_since or now
            self.last_promql_error = (
                f"{len(failures)} of {total} PromQL quer{'y' if total == 1 else 'ies'} could not "
                f"be evaluated — first: {failures[0]}"
            )
        else:
            self.promql_blind_since = None
            self.last_promql_error = None
        return fired

    def _settle_promql(
        self, det: DetectBlock, matched: dict[tuple[str, str], str], complete: bool,
        now: float, shadow: bool,
    ) -> list[Finding]:
        states = self._shadow_states if shadow else self._states
        fired: list[Finding] = []
        for (namespace, name), evidence in matched.items():
            key = (det.playbook, namespace, name)
            state = states.get(key)
            if state is None:
                state = _KeyState(armed_at=now, last_match=now, evidence=evidence,
                                  source="promql")
                states[key] = state
            else:
                state.last_match = now
            if not state.fired and now - state.armed_at >= det.debounce_seconds:
                if shadow:
                    self._emit_shadow(det, namespace, name, state)
                else:
                    fired.append(self._fire(det, namespace, name, state))
        if complete:
            for key, state in list(states.items()):
                if (key[0] == det.playbook and state.source == "promql"
                        and (key[1], key[2]) not in matched):
                    del states[key]   # the condition cleared — a recurrence may fire again
        return fired

    async def run_promql(self, interval: float = _PROMQL_INTERVAL) -> None:
        """Background PromQL-predicate loop (#20); separate from the 1s tick and the trend loop."""
        interval = max(float(interval), _PROMQL_MIN_INTERVAL)
        while True:
            await asyncio.sleep(interval)
            try:
                await self.evaluate_promql()
            except Exception as exc:
                # A sweep that died part-way looked at some detectors and not others.
                self.promql_blind_since = self.promql_blind_since or time.time()
                self.last_promql_error = redact_secrets(
                    f"the PromQL sweep failed: {exc}", max_chars=300)
                logger.warning(f"detector_promql_error: {self.last_promql_error}")

    def recent_findings(self, limit: int = 100, since: float = 0.0) -> list[dict]:
        out = [f.to_dict() for f in self.findings if f.fired_at >= since]
        return out[-limit:]


def project_eta(
    samples: list[tuple[float, float]],
    threshold: float,
    direction: str = "rising",
    min_r2: float = 0.5,
) -> tuple[float | None, float]:
    """Least-squares projection of the threshold-crossing ETA, in seconds.

    Returns (eta_seconds, r2). eta is None when: <2 samples, the series is flat
    (zero variance), the fit is noisier than min_r2, the slope moves *away* from
    the threshold, the metric is already past it, or the crossing is in the past.
    Pure + deterministic — no numpy, no LLM.
    """
    n = len(samples)
    if n < 2:
        return None, 0.0
    x0 = samples[0][0]
    xs = [s[0] - x0 for s in samples]
    ys = [s[1] for s in samples]
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None, 0.0
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    slope = sxy / sxx
    r2 = (sxy * sxy) / (sxx * syy)
    if r2 < min_r2:
        return None, r2
    current = ys[-1]
    if direction == "falling":
        if slope >= 0 or current <= threshold:
            return None, r2
    else:  # rising
        if slope <= 0 or current >= threshold:
            return None, r2
    eta = (threshold - current) / slope
    if eta <= 0:
        return None, r2
    return eta, r2


def _extract_samples(series: dict) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for v in series.get("values") or []:
        try:
            ts = float(v[0])
            val = float(v[1])
        except (TypeError, ValueError, IndexError):
            continue
        if val != val or val in (float("inf"), float("-inf")):  # NaN / Inf
            continue
        out.append((ts, val))
    return out


def _is_node_series(labels: dict, query: str) -> bool:
    """Is this series about a node? Then its `pod`/`namespace` labels name the exporter.

    Pod metrics carry a `node` label too, so the label alone does not settle it; the metric does.
    A name with `:` is a recording rule, and those starting `node_` are about containers.
    """
    if not labels.get("node"):
        return False
    name = str(labels.get("__name__") or "")
    if name:
        return ":" not in name and name.startswith(("kube_node_", "node_"))
    return bool(_NODE_METRIC_IN_QUERY.search(query)) and "kube_pod_" not in query


def _series_target(series: dict, object_label: str | None, query: str = "") -> tuple[str, str]:
    labels = series.get("metric", {}) or {}
    if not object_label and _is_node_series(labels, query):
        return CLUSTER_SCOPE, str(labels["node"])
    namespace = labels.get("namespace") or CLUSTER_SCOPE
    if object_label:
        name = labels.get(object_label) or "unknown"
    else:
        name = (
            labels.get("pod")
            or labels.get("persistentvolumeclaim")
            or labels.get("node")
            or labels.get("container")
            or labels.get("instance")
            or "unknown"
        )
    return namespace, name


def _promql_target(series: dict, query: str = "") -> tuple[str, str]:
    """(namespace, object) for one element of a PromQL result vector.

    The first label in `_PROMQL_OBJECT_LABELS` names the object. A series carrying none of them
    is keyed by its full label set instead of `"unknown"`: two different series must never share
    a debounce key, or the second one could never fire while the first is held.

    A series about a node is cluster-scoped and named by its `node` label, ahead of any `pod`
    label: its `pod` and `namespace` labels, if any, are the exporter's.
    """
    labels = series.get("metric", {}) or {}
    if _is_node_series(labels, query):
        return CLUSTER_SCOPE, str(labels["node"])
    namespace = labels.get("namespace") or CLUSTER_SCOPE
    for label in _PROMQL_OBJECT_LABELS:
        if labels.get(label):
            return (CLUSTER_SCOPE if label == "node" else namespace), str(labels[label])
    rest = sorted((k, v) for k, v in labels.items() if k not in ("__name__", "namespace"))
    if not rest:
        return namespace, str(labels.get("__name__") or "cluster")
    return namespace, "{" + ",".join(f"{k}={v}" for k, v in rest) + "}"


def _promql_evidence(query: str, series: dict) -> str:
    """One line of evidence: the query that matched and the series' current value.

    Only the value is quoted from the result. Labels are not: the object and namespace are
    already on the finding, and the remaining label values are cluster text that the
    protected-namespace rule in `_summarise` keeps out of findings.
    """
    value = series.get("value")
    current = value[1] if isinstance(value, (list, tuple)) and len(value) == 2 else "?"
    return f"promql {' '.join(query.split())[:120]!r} = {current}"


def promql_unavailable_reason() -> str | None:
    """Why this deployment would not evaluate `promql:` predicates — None when it would.

    Read by the loaders (a block whose only predicates are PromQL is not loaded where nothing
    evaluates them), by the NL-authoring gate (`authoring.deployment_errors`) and by the
    shadow-findings `watching` field, so all three give the same answer.
    """
    if not settings.PROMQL_DETECTION_ENABLED:
        return "PROMQL_DETECTION_ENABLED is false"
    if not (settings.PROMETHEUS_URL or "").strip():
        return "PROMETHEUS_URL is not set"
    return None


def _is_deletion(obs: Observation) -> bool:
    return obs.kind in ("pod_status", "node_status") and obs.fields.get("watch_type") == "DELETED"


def _clears(state: _KeyState, obs: Observation) -> bool:
    """Does this non-matching observation show that the armed condition is over?"""
    if obs.kind == "pod_status":
        return True
    if obs.kind != "node_status" or obs.fields.get("status", "").startswith("Unknown"):
        return False                       # an unknown node is not a recovered one
    # A key a status armed ends when the status stops matching. A key only an Event armed (disk
    # pressure leaves the node Ready) ends only when nothing about the node is wrong.
    return state.held or bool(obs.fields.get("healthy"))


# A Kubernetes event `message` is arbitrary cluster text: mount failures name Secrets, image
# pulls name registries and auth errors, probe failures quote URLs and payloads. Every other
# field a finding carries is an enum or an object name; this one is not.
_WITHHELD_MESSAGE = "<withheld: protected namespace>"


def _summarise(obs: Observation) -> str:
    """One line of evidence for a finding.

    **The sensorium watches cluster-wide and the blocklist does not reach it** — by design: it
    runs `kubectl get pods -A --watch` as a raw subprocess, not through `run_kubectl`, and it has
    to, or the watchtower could not tell a quiet cluster from an unwatched one (pass 80). But
    until 2026-08-20 the *free text* came with it: a finding in `kube-system`, `monitoring` or
    `kubeintellect` carried up to 140 characters of raw event message, and `GET /v1/findings`
    returns it to every caller without consulting a role at all — while the RBAC table in
    `docs/security.md` said infrastructure-namespace reads were **Blocked** for admin, operator
    and readonly alike.

    The signal is kept, because an operator does need to know coredns is crash-looping and
    dropping the finding would blind the digest. The arbitrary text is not: `reason` is a
    Kubernetes-defined enum and survives, the message does not.
    """
    if obs.kind == "pod_status":
        return f"pod status={obs.fields.get('status', '')}"
    if obs.kind == "event":
        reason = obs.fields.get("reason", "")
        if obs.namespace.strip().lower() in settings.kubectl_blocked_namespaces:
            return f"event reason={reason} message={_WITHHELD_MESSAGE}"
        message = obs.fields.get("message", "")[:140]
        return f"event reason={reason} message={message}"
    if obs.kind == "node_status":
        return f"node status={obs.fields.get('status', '')}"
    return obs.kind


def load_detectors() -> tuple[DetectBlock, ...]:
    """Build detector set from the playbook registry's compiled detect blocks."""
    from app.agent.playbooks import list_playbooks

    blocks = []
    promql_off = promql_unavailable_reason()
    for pb in list_playbooks():
        det = getattr(pb, "detect", None)
        if det is None:
            continue
        if promql_off and det.promql and not (det.watch_predicates or det.trend_predicates):
            # Would load, count toward the detector total, and never fire. No shipped playbook
            # has this shape (all of them pair PromQL with watch predicates); a hand-written one
            # is refused out loud rather than loaded inert.
            logger.warning(
                "detector %r has only promql predicates and PromQL detection is unavailable "
                "(%s) — not loaded; it could never fire here", det.playbook, promql_off,
            )
            continue
        blocks.append(det)
    return tuple(blocks)


def _is_detect_block(predicate: object) -> bool:
    """A DB detector row holds a recompilable detect block iff it has predicates.

    (Consolidation 'learned' rows store {derived_from_playbooks, pattern} — those
    are not detect blocks and are skipped.)

    ``promql`` is in the list since #20 (it is evaluated). Whether this deployment evaluates it
    is decided per predicate in ``load_db_detectors``.
    """
    return isinstance(predicate, dict) and any(
        k in predicate for k in EVALUATED_PREDICATE_KEYS
    )


async def load_db_detectors(
    cluster_id: str = "global",
) -> tuple[tuple[DetectBlock, ...], tuple[DetectBlock, ...]]:
    """Compile NL-authored / promoted detectors from the DB → (active, shadow).

    Only rows whose `predicate` is a real detect block are compiled. No pool, or a query that
    returns nothing, means exactly one thing: **there are no DB detectors**, and empty tuples
    say so.

    A query that FAILED means something else entirely, and raises `DetectorStoreUnavailable`
    rather than returning empty tuples. It used to return them, and the only caller assigns the
    result straight into the live engine — so a transient DNS blip silently unloaded every
    promoted detector until the next successful refresh, measured 2026-08-24:

        DB reachable, 3 promoted   engine.detectors = 23  (playbooks 20 + db 3)
        next refresh, query raises engine.detectors = 20  (playbooks 20 + db 0)   ← disarmed

    `_refresh_db_detectors` already had the correct handler for this; it was unreachable.

    **`global` rows are loaded on every cluster.** The write path — `stage_candidate`,
    `promote_candidate`, `demote_candidate`, `list_detectors` — all default `cluster_id="global"`,
    while this reader is called with the deployment's own `get_cluster_id()`. Nothing reconciled
    the two, so on any deployment that sets `CLUSTER_ID` (which the Helm chart does) an
    NL-authored detector was stored, listed as `shadow`, promotable and demotable — and never
    loaded, never evaluated, by design of the query alone.

    Measured on the campaign's soak cluster 2026-08-25: 8 detectors in the DB under
    `cluster_id='global'`, engine loading for `f3-shadow-soak-r2`, zero rows matched. The 24-hour
    F3 shadow soak that ran against it reported `false_positive_rate: 0.0` — a flawless score
    produced by evaluating nothing, which is exactly the outcome its own driver was written to
    refuse. The driver checked the DB status, because that is the only thing the API exposed.

    `global` is not a magic cluster name here; it is the write path's word for "everywhere", and
    this is where that word finally means something. A row stored under a specific cluster id
    still loads only there.
    """
    from app.detectors.models import parse_detect_block
    from app.detectors.predicate_shape import (
        predicate_health_errors,
        predicate_liveness_errors,
        promql_shape_errors,
        trend_liveness_errors,
    )
    from app.detectors.review import DetectorStoreUnavailable
    from app.memory import service

    pool = service._pool
    if pool is None:
        return (), ()
    try:
        rows = await pool.fetch(
            "SELECT name, predicate, status FROM detectors"
            " WHERE cluster_id IN ($1, 'global') AND status IN ('active', 'shadow')",
            cluster_id,
        )
    except Exception as exc:
        logger.warning(f"load_db_detectors: query failed: {exc}")
        raise DetectorStoreUnavailable(f"detector store query failed: {exc}") from exc
    active: list[DetectBlock] = []
    shadow: list[DetectBlock] = []
    # Four of the five ways a row is dropped below used to `continue` in complete silence, so a
    # table full of malformed rows was indistinguishable from an empty table. Counted, then
    # reported once — a per-row warning on every refresh would be its own kind of noise.
    skipped: list[str] = []
    for r in rows:
        pred = r["predicate"]
        if isinstance(pred, str):
            try:
                pred = json.loads(pred)
            except json.JSONDecodeError:
                skipped.append(f"{r['name']}: predicate is not valid JSON")
                continue
        if not _is_detect_block(pred):
            skipped.append(f"{r['name']}: predicate is not a detect block")
            continue
        try:
            block = parse_detect_block(r["name"], pred)
        except Exception as exc:
            skipped.append(f"{r['name']}: predicate did not compile ({exc})")
            continue
        if block is None:
            skipped.append(f"{r['name']}: predicate compiled to nothing")
            continue
        # Compiling is not the same as being able to fire. `validate_detect_block` gates the
        # authoring endpoint, but it is not the only way a row reaches this table —
        # consolidation writes here too, promotion only flips `status`, and any row stored
        # before that gate existed is still here. This is the one point every DB detector
        # passes through, so it is where the check has to be. A dead SHADOW row is the worst
        # case: it accrues zero firings, and zero firings are read as precision evidence by
        # the human deciding whether to promote it.
        #
        # The refusal is PER PREDICATE, not per row, and that distinction is load-bearing.
        # `nl:soak-replicas-short` carries a trend predicate pinned to the authoring model's
        # own `{deployment="your-deployment-name"}` template AND a Pod predicate `^Running$`.
        # The template can never match a series; `^Running$` matches every healthy pod on the
        # cluster. Refusing the whole row for the first would have deleted the second — and the
        # second is a false-positive source on a lane whose endpoint IS the false-positive rate.
        # Dropping it would have moved that rate toward the pre-registered direction by
        # removing evidence, which is the worst way to be wrong here.
        live_watch = tuple(p for p in block.watch_predicates
                           if not predicate_liveness_errors(p))
        # Trend predicates were exempt until 2026-08-25. Two of the eight rows on the F3 soak
        # cluster forecast `kube_deployment_status_replicas{deployment="your-deployment-name"}`
        # — the authoring model's own template, stored verbatim. They loaded, matched no series,
        # and their silence was indistinguishable from a healthy cluster.
        live_trend = tuple(tp for tp in block.trend_predicates
                           if not trend_liveness_errors(tp))
        dropped = [msg for p in block.watch_predicates for msg in predicate_liveness_errors(p)]
        dropped += [msg for tp in block.trend_predicates for msg in trend_liveness_errors(tp)]
        # PromQL (#20): a query of a shape that cannot fire is dropped like a dead watch
        # predicate; on a deployment that does not evaluate PromQL at all, EVERY query is
        # dropped, with the reason, so the row is not counted as watching with them.
        promql_off = promql_unavailable_reason()
        live_promql = tuple(q for q in block.promql
                            if not promql_off and not promql_shape_errors(q))
        if promql_off:
            dropped += [f"promql {q[:60]!r} is not evaluated on this deployment ({promql_off})"
                        for q in block.promql]
        else:
            dropped += [msg for q in block.promql for msg in promql_shape_errors(q)]
        if dropped and not (live_watch or live_trend or live_promql):
            logger.warning(
                "db_detector_can_never_fire name=%r status=%r reason=%s — not loaded",
                r["name"], r["status"], dropped[0],
            )
            continue
        if dropped:
            logger.warning(
                "db_detector_predicate_can_never_fire name=%r status=%r reason=%s — that "
                "predicate is dropped; the detector still loads with %d live predicate(s)",
                r["name"], r["status"], dropped[0],
                len(live_watch) + len(live_trend) + len(live_promql),
            )
            block = replace(block, watch_predicates=live_watch, trend_predicates=live_trend,
                            promql=live_promql, dropped_predicates=tuple(dropped))
        # A live predicate that matches a healthy object is NOT dropped — see
        # `DetectBlock.fires_on_healthy`. It is loaded, evaluated, and named, so an operator
        # reading the detector's findings can see why there are so many of them.
        unhealthy = [msg for p in block.watch_predicates for msg in predicate_health_errors(p)]
        if unhealthy:
            logger.warning(
                "db_detector_fires_on_healthy_objects name=%r status=%r reason=%s — LOADED "
                "anyway; its findings are not evidence of a fault",
                r["name"], r["status"], unhealthy[0],
            )
            block = replace(block, fires_on_healthy=tuple(unhealthy))
        (active if r["status"] == "active" else shadow).append(block)
    if skipped:
        logger.warning(
            f"load_db_detectors: {len(skipped)} of {len(rows)} stored detector(s) were not "
            f"loaded — {'; '.join(skipped[:5])}"
            + (f" (+{len(skipped) - 5} more)" if len(skipped) > 5 else "")
        )
    return tuple(active), tuple(shadow)
