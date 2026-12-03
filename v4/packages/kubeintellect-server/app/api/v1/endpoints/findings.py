"""GET /v1/findings — detector firings (zero-token known-failure detection)."""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.detectors.perception import DISABLED, perception_gaps, perception_state
from app.detectors.service import get_engine
from app.sensorium.k8s_watcher import queue_stats

router = APIRouter()


@router.get("/findings")
async def list_findings(
    limit: int = Query(default=100, ge=1, le=500),
    since: float = Query(default=0.0, ge=0.0),
):
    """Recent findings from the detector engine (in-memory ring; the durable
    record lives in the flight recorder under episode findings:<cluster_id>).

    `sensorium` and `predictive` come from `detectors.perception`, which the
    morning digest reads too — the two surfaces answer for the same window and
    must not be able to disagree about whether anything was watching.
    """
    engine = get_engine()
    state = perception_state(engine)
    # The same sentences the digest reports, so a client that only shows rows (a dashboard)
    # can show why there may be none.
    gaps = perception_gaps(state)
    if state.sensorium == DISABLED:
        return {"sensorium": DISABLED, "sensorium_reason": state.sensorium_reason,
                "gaps": gaps, "gap_count": len(gaps),
                "streams": [], "queue": queue_stats(), "findings": []}

    return {
        "gaps": gaps,
        "gap_count": len(gaps),
        "sensorium": state.sensorium,
        "sensorium_reason": state.sensorium_reason,
        "detectors": state.detectors,
        "predictive": state.predictive,
        "predictive_detectors": state.predictive_detectors,
        "predictive_error": state.predictive_error,
        # Instant PromQL predicates (#20): off | starting | active | blind. `blind` means a
        # query in the last sweep could not run, so an absent metric-side finding is not
        # evidence the condition is absent.
        "promql": state.promql,
        "promql_detectors": state.promql_detectors,
        "promql_error": state.promql_error,
        "streams": state.streams,
        # Queue depth and shed count. `shed_total > 0` means the sensorium is DROPPING
        # observations — detection is lossy and this endpoint is the only place that says so.
        # Reported next to `streams` because "connected but shedding" and "not connected" are
        # different failures with the same symptom: findings that should have fired and did not.
        "queue": queue_stats(),
        "findings": engine.recent_findings(limit=limit, since=since) if engine else [],
    }
