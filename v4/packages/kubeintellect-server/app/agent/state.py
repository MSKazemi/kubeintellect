"""LangGraph state types for KubeIntellect V2."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field
from typing_extensions import TypedDict


def _findings_reducer(left: list, right: list | None) -> list:
    """Accumulate subagent findings from parallel fan-out.

    ``None`` is the reset sentinel: emitted by memory_loader at the start of
    every turn so stale findings from a prior RCA never bleed into the next.
    A normal list (including ``[]``) is appended so all 4 parallel subagents
    contribute their finding correctly.
    """
    if right is None:
        return []
    return (left or []) + right


def _union_reducer(left: list[str] | None, right: list[str] | None) -> list[str]:
    """Add-only set: a name once recorded stays, whatever order two turns store their input in."""
    return sorted(set(left or []) | set(right or []))


# ── Subagent structured output ────────────────────────────────────────────────


class AgentFinding(BaseModel):
    """Structured finding from one RCA specialist subagent."""
    domain: str = Field(description="Specialist domain: pod | metrics | logs | events")
    signals: list[str] = Field(description="Key signals observed (kubectl/prometheus/loki output highlights)")
    hypothesis: str = Field(description="Root-cause hypothesis for this domain")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence score 0-1")
    evidence: list[str] = Field(description="Verbatim excerpts or metric values supporting the hypothesis")
    tool_calls_made: list[str] = Field(default_factory=list, description="Tools invoked by this subagent")


# ── Investigation plan ────────────────────────────────────────────────────────


class PlanStep(BaseModel):
    """One step in a coordinator investigation plan."""
    description: str
    # "failed" exists because "done" was set unconditionally once a tool batch returned, and
    # `_run_one` turns every tool exception into an ordinary ToolMessage — so a step whose
    # every tool errored rendered a green ✓ in the live plan. Measured 2026-08-24.
    status: Literal["pending", "in_progress", "done", "skipped", "failed"] = "pending"


# ── Synthesizer structured output ─────────────────────────────────────────────


class RCAResult(BaseModel):
    """Final synthesized RCA from the coordinator."""
    root_cause: str = Field(description="Single-sentence root cause statement")
    confidence: float = Field(ge=0.0, le=1.0)
    supporting_evidence: list[str]
    conflicting_evidence: list[str] = Field(default_factory=list)
    reasoning: str = Field(description="Chain-of-thought reasoning over the subagent findings")
    recommended_fix: str = Field(description="Concrete kubectl/config fix recommendation")
    affected_domain: list[str] = Field(default_factory=list, description="Which domains contributed")


# ── Main graph state ───────────────────────────────────────────────────────────


class AgentState(TypedDict):
    """State carried through the KubeIntellect coordinator graph."""
    # Message history — LangGraph reducer appends new messages automatically
    messages: Annotated[list[BaseMessage], add_messages]

    # Loaded from DB before coordinator runs (pinned system context)
    memory_context: str

    # Pre-fetched by context_fetcher node: live pod state + warning events.
    # Injected into coordinator system prompt so it can answer without extra tool calls.
    cluster_snapshot: str

    # Subagent findings accumulated via parallel fan-out.
    # Uses _findings_reducer so all 4 subagents contribute (not last-write-wins)
    # and memory_loader can reset with None between turns.
    findings: Annotated[list[AgentFinding], _findings_reducer]

    # Set by coordinator when the LLM requests a parallel RCA fan-out.
    # Consumed by route_coordinator to dispatch the 4 specialist subagents.
    # Reset to False by the per-turn initial state (no reducer → plain overwrite).
    rca_required: bool

    # Final RCA (set by synthesizer node, None until synthesis is done).
    # Stored as plain dict (not RCAResult) to avoid LangGraph msgpack serialization warnings.
    rca_result: dict | None

    # Set by coordinator when the LLM emits a TARGETED sentinel.
    # Consumed by targeted_investigator; cleared after the investigation runs.
    targeted_investigation: dict[str, str] | None

    # HITL state — set when run_kubectl raises HITLRequired
    pending_hitl: dict[str, Any] | None   # {action_id, command, risk_level, human_summary}

    # ── Snapshot health flags ─────────────────────────────────────────────────
    # Set by context_fetcher; consumed by the coordinator prompt to bias toward
    # snapshot-only answers when the cluster is clean and the question is
    # list-shaped. NEVER a hard gate — the prompt only suggests, it doesn't
    # block tool calls.
    snapshot_has_issues: bool       # any pod NOT in Running/Completed/Succeeded
    snapshot_has_warnings: bool     # any Warning event in the snapshot
    snapshot_pod_count: int         # total pods seen in snapshot
    snapshot_read_failed: bool      # the kubectl read failed — the flags above mean nothing
    # The read succeeded and the text is real, but it is not all of it: a listing longer
    # than the cap was sliced. Separate from the two health flags on purpose — those say
    # "unhealthy workloads were observed", and are shown to the user in those words, so a
    # cluster nobody could measure must not be reported as an unhealthy one. It gates the
    # answer-from-the-snapshot shortcut instead (#140).
    snapshot_complete: bool
    snapshot_built_at: float        # unix timestamp when context_fetcher ran

    # ── Investigation plan ────────────────────────────────────────────────────
    # Coordinator emits this for queries requiring 3+ tool calls. Surfaced via
    # PlanEvent on the SSE stream and persisted in audit logs (when configured).
    investigation_plan: list[PlanStep] | None

    # ── Matched playbooks ─────────────────────────────────────────────────────
    # Names of failure-pattern playbooks whose triggers fired against the
    # snapshot. Coordinator renders the matched playbook details into its
    # system prompt to guide deterministic investigation.
    matched_playbooks: list[str]

    # Conversation / session metadata
    session_id: str
    user_id: str
    user_role: str   # "superadmin" | "admin" | "operator" | "readonly" — injected by API auth layer
    # Every role that has started a turn in this session. api/v1/session_access.py reads it: a key that cannot
    # decide a change is kept out of a session one that can has written in, or that has no record at all.
    writer_roles: Annotated[list[str], _union_reducer]
    # Provenance of the turn, and the ONLY input to the memory write-admission trust
    # score (memory/security.py). It must never be derivable from anything a chat client
    # sends: `user_id` is `body.user`, a free-form request field, so trusting it let any
    # caller claim sensor provenance and skip every MINJA validator. Set by the in-process
    # caller (watchtower passes "detector"); the HTTP endpoint cannot pass it at all.
    trigger_source: str   # "detector" | "user_query"

    # Cluster identity (R1) — populated by context_fetcher; used to scope
    # reflexion outcomes and pattern hints so that learnings from one cluster
    # never leak into queries against a different cluster.
    cluster_id: str


# ── Subagent-scoped state (used in Send payload) ───────────────────────────────


class SubagentInput(TypedDict):
    """Payload sent to each specialist subagent via Send API."""
    domain: str           # pod | metrics | logs | events
    session_id: str
    user_id: str
    user_role: str   # "admin" | "readonly"
    messages: list[BaseMessage]
    memory_context: str
    evidence_bundle: str  # pre-fetched cluster snapshot (pods + warning events)
