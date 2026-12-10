"""context_fetcher node — pre-fetches pod + event snapshot before the coordinator runs."""
from __future__ import annotations

import asyncio
from typing import Optional
import subprocess
import time

from langchain_core.runnables import RunnableConfig

from app.agent.state import AgentState
from app.core.config import settings
from app.streaming.emitter import StatusEvent, emit
from app.tools.kubectl_tool import (
    _connection_flag_in,
    _extract_namespace,
    _is_all_namespaces,
    _unresolved_placeholder_in_args,
)
from app.tools.namespace_guard import (
    drop_blocked_table_rows,
    protected_message,
    withheld_sentence,
)
from app.tools.output_policy import (
    POLICY_LINE_RE,
    UNAVAILABLE_MARKER,
    truncation_marker,
)
from app.utils.logger import get_logger

logger = get_logger(__name__)

_SNAPSHOT_MAX_CHARS = 8_000

# A policy sentence is not cluster data. It shares a line shape with a table row, so every
# scanner in this module has to be able to tell them apart.
_POLICY_PREFIX = "[Protected]"

# Pod phases that count as "healthy" — anything else flips snapshot_has_issues.
# (Note: STATUS column from `kubectl get pods` mixes phases and reasons —
#  e.g. "CrashLoopBackOff", "ImagePullBackOff". We treat any value not in this
#  set as an issue, which is what we want.)
_HEALTHY_POD_STATUSES = frozenset({"Running", "Completed", "Succeeded"})


def _data_row_count(table: str) -> int:
    """Rows of a kubectl table that are actual resources — not the header, not policy text.

    Policy text is matched with the shared predicate rather than a `[Protected]` prefix,
    so a truncation marker is not counted as a warning event. Otherwise a cut events
    listing grows a warning out of the sentence saying the listing was cut.
    """
    rows = [
        ln for ln in table.splitlines()
        if ln.strip() and not POLICY_LINE_RE.search(ln)
    ]
    return max(len(rows) - 1, 0)  # the first surviving line is the header


def _scan_snapshot(
    pods_out: str,
    events_out: str,
    *,
    pods_ok: bool = True,
    events_ok: bool = True,
) -> tuple[bool, bool, int]:
    """Return (has_issues, has_warnings, pod_count) by scanning kubectl output.

    Cheap line-based parse — no extra subprocess calls. The pod table format is:
        NAMESPACE   NAME   READY   STATUS   RESTARTS   AGE
    We index the STATUS column by header position to be robust to column widths.

    ``pods_ok`` / ``events_ok`` say whether the command that produced each string
    actually succeeded. **They are not optional in spirit.** Until 2026-08-20 this
    function was handed kubectl's *stderr* whenever a read failed — the runner
    returned ``proc.stdout or proc.stderr`` without ever looking at the exit code —
    and parsed it as a pod table. Measured against the real binary, that produced
    two different lies depending on how many lines the error had:

      * ``error: You must be logged in to the server (Unauthorized)`` — one line,
        consumed as the header row ⇒ ``pod_count=0, has_issues=False``: an
        unreachable cluster reported as an empty, healthy one.
      * a real connection failure, which kubectl prints as three lines ⇒ the two
        ``E0820 …`` lines have enough whitespace-separated columns to be counted
        as pods ⇒ ``pod_count=2``, a quantity invented out of an error message.

    A caller that cannot say whether the read worked gets the old behaviour, so the
    defaults are the unsafe ones. Every in-tree caller passes the flags.
    """
    has_issues = False
    pod_count = 0

    if not pods_ok:
        # Nothing about the cluster is known. Callers distinguish this from a real
        # empty cluster via the flag they passed in, not via these values.
        return False, False, 0

    lines = pods_out.splitlines()
    status_idx: int | None = None
    for line in lines:
        stripped = line.strip()
        if not stripped or POLICY_LINE_RE.search(stripped):
            # The withheld-rows sentence has enough whitespace-separated columns to be read
            # as a pod. Counting the notice that rows were removed as one of the rows would
            # be its own small lie, and it would flip has_issues on its wording.
            #
            # The test is the shared policy-line predicate, not a `[Protected]` prefix: the
            # truncation marker appended after the cap begins `[truncated`, matches no
            # prefix check, and was duly counted as a pod whose STATUS column read
            # `omitted` — inventing a pod and an issue out of the notice saying pods were
            # missing. Exactly the failure the two lines above describe, one marker later.
            continue
        cols = line.split()
        if status_idx is None:
            # Header row — find STATUS column index. Fallback to 3 (default layout).
            try:
                status_idx = [c.upper() for c in cols].index("STATUS")
            except ValueError:
                status_idx = 3
            continue
        if len(cols) <= status_idx:
            continue
        pod_count += 1
        status = cols[status_idx]
        if status not in _HEALTHY_POD_STATUSES:
            has_issues = True

    # A failed events read is not "no warnings", and its stderr is not a warning list.
    # Neither is a table whose only surviving lines are the header and the policy notice:
    # after the blocked-namespace filter, a cluster whose every warning is in `kube-system`
    # leaves exactly that, and `bool(text.strip())` used to call it a warning.
    has_warnings = (
        events_ok
        and _data_row_count(events_out) > 0
        and "No resources found" not in events_out
    )
    return has_issues, has_warnings, pod_count


def _filter_snapshot_output(args: list[str], output: str) -> tuple[str, int]:
    """Remove blocked-namespace rows from a cluster-wide snapshot. Returns ``(text, dropped)``.

    `-n <blocked>` is refused before it runs; `--all-namespaces` names no namespace in
    particular, so it has to be filtered on the way back — exactly as `run_kubectl` filters the
    output of the identical command. The withheld sentence goes in because the alternative is a
    short listing that reads as a complete one: the model is being handed this table as *the*
    state of the cluster, with no request of its own to compare it against.

    The count comes back instead of the sentence so the caller can append it **after** the
    length cap. Appending it here put it at the end of a 34 000-character table that was then
    sliced to 8 000, which deleted the one line saying the listing was not complete — the exact
    outcome the sentence exists to prevent.
    """
    if not _is_all_namespaces(args):
        return output, 0
    kept, dropped = drop_blocked_table_rows(output)
    if not dropped:
        return output, 0
    return kept, dropped


def _snapshot_refusal(args: list[str]) -> str | None:
    """Why this read must not run, or None — the same policy `run_kubectl` applies.

    This module is a **second kubectl executor**. It exists because the snapshot is a fixed,
    internal read that should not pay for tool dispatch — but until 2026-08-20 "internal" was
    taken to mean "trusted", and it ran whatever it was handed. Two of its three callers pass
    an argument list that is not fixed at all:

      * `targeted_investigator` builds `-n <namespace>` out of a namespace the **model wrote**
        in a `TARGETED:` line. Measured: `run_kubectl` refuses
        `kubectl describe pod etcd-control-plane -n kube-system` with `[Protected]`, while the
        same read through this function returned the full description — environment variable
        names, mounted certificate paths — straight into the prompt.
      * `_verify_resolution` passes a namespace derived from the applied manifest.

    So the gate belongs here, at the one place the subprocess is actually launched, and it is
    the blocklist itself rather than a second reading of it. The connection/identity family is
    refused for the same reason it is refused in `run_kubectl`: which cluster this talks to is
    the deployment's decision, and a value the model wrote must not be able to change it.
    """
    conn_flag = _connection_flag_in(args)
    if conn_flag:
        return (
            f"{_POLICY_PREFIX} '{conn_flag}' is not permitted. Which cluster this connects to, "
            "and the identity it uses, are fixed by the deployment."
        )
    namespace = _extract_namespace(args)
    if namespace and namespace.strip().lower() in settings.kubectl_blocked_namespaces:
        return protected_message(namespace)
    # A `TARGETED: namespace=<ns>, pod=<pod>` line copied from planning notation names nothing.
    # `run_kubectl` refuses the same argument (#173); here it must not reach kubectl either.
    placeholder = _unresolved_placeholder_in_args(args)
    if placeholder:
        return (
            f"{_POLICY_PREFIX} unresolved placeholder {placeholder!r} is not a resource name; "
            "nothing was read."
        )
    return None


def _kubectl_snapshot(args: list[str], config: RunnableConfig | None = None) -> tuple[bool, str, bool]:
    """Run a read-only kubectl command. Returns ``(ok, text, complete)``.

    ``config`` is the run config of the turn the read is for. It decides whose identity the read uses, exactly as for
    `run_kubectl` (`kubectl_tool._kubectl_env`): a namespace-bound session's own, the read-only identity for a `readonly`
    key, the server's otherwise. Without it a bound session's pre-fetch reads ran as the server, in a namespace the
    model named (independent review of ADR-007 Phase 6, finding 4). No identity, no read: ``ok`` is False.

    ``ok`` is False when kubectl exited non-zero, could not be started, or timed
    out. The text is still returned — it is the operator-facing explanation — but
    a caller must not treat it as cluster data. See ``_scan_snapshot`` for what
    happened while nothing checked the exit code.

    ``complete`` is False when the output was longer than the cap. It is a separate
    fact from ``ok``: the read succeeded, the text is real, and it is *not all of
    it*. Nothing carried that before, so a 401-pod listing whose one
    `CrashLoopBackOff` sorted past 8 000 characters arrived as ``ok=True`` with no
    marker, `_scan_snapshot` found no unhealthy status in what survived, and the
    coordinator was handed "85 pods, issues=false, warnings=false" together with an
    instruction to prefer answering "is the cluster healthy" from it (#140).

    Completeness is deliberately not folded into ``has_issues``. That flag means
    "unhealthy workloads were observed", and it is rendered to the user in those
    words; a cluster nobody could measure is not a cluster reported as unhealthy.
    """
    refusal = _snapshot_refusal(args)
    if refusal:
        logger.warning("context_fetcher: refused snapshot read %r: %s", args, refusal)
        return False, refusal, True

    from app.tools import session_identity
    from app.tools.kubectl_tool import _kubectl_env

    try:
        env = _kubectl_env(config)
    except session_identity.IdentityUnavailable as exc:
        logger.warning("context_fetcher: session identity unavailable, %r not read: %s", args[:2], exc)
        return False, f"[Session identity unavailable] {exc}", False
    try:
        proc = subprocess.run(
            ["kubectl"] + args,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=settings.KUBECTL_TIMEOUT_SECONDS,
            env=env,
            shell=False,
            check=False,
        )
        out = proc.stdout or proc.stderr or ""
        if proc.returncode != 0:
            logger.warning(
                "context_fetcher: kubectl %s exited %d: %s",
                " ".join(args[:2]), proc.returncode,
                (proc.stderr or "").strip().splitlines()[-1:] or ["(no stderr)"],
            )
            return False, out[:_SNAPSHOT_MAX_CHARS], False
        filtered, dropped = _filter_snapshot_output(args, out)
        return True, _cap_with_notices(filtered, dropped), len(filtered) <= _SNAPSHOT_MAX_CHARS
    except Exception as exc:
        logger.warning(f"context_fetcher: kubectl {' '.join(args[:2])} failed: {exc}")
        return False, f"(unavailable: {exc})", False


def _cap_with_notices(text: str, dropped: int) -> str:
    """Apply the length cap, then say what the cap and the filter each removed.

    Order is the whole point. Both notices are appended after the slice, because a
    notice inside the slice is a notice that can be sliced off — and the two that
    belong here are precisely the ones that say the text above them is incomplete.
    """
    notices = []
    if dropped:
        notices.append(withheld_sentence(dropped, "row"))

    if len(text) <= _SNAPSHOT_MAX_CHARS:
        if not notices:
            return text
        return text.rstrip("\n") + "\n" + "\n".join(notices) + "\n"

    # Cut on a line boundary. A character slice ends mid-row, and the fragment it leaves
    # still has enough columns to be parsed: `default app-1 1/1 Runni` was counted as a
    # pod whose STATUS is `Runni`, which is not a healthy phase, so a listing of nothing
    # but Running pods reported an issue — a fabricated one, out of a severed word.
    cut = text[:_SNAPSHOT_MAX_CHARS]
    boundary = cut.rfind("\n")
    body = (cut[:boundary] if boundary > 0 else cut).rstrip("\n")
    notices.append(truncation_marker(
        len(text) - len(body), "chars",
        "narrow the read with -n or -l; absence here is not evidence",
    ))
    return body + "\n" + "\n".join(notices) + "\n"


def _run_kubectl_snapshot(args: list[str], config: RunnableConfig | None = None) -> str:
    """Text-only wrapper, for callers that render the output for a human.

    A failed read comes back as an explicit unavailable line rather than raw stderr.
    The wrapper used to drop ``ok`` on the floor, so `targeted_investigator` fenced
    `error: You must be logged in to the server (Unauthorized)` under a
    `### Pod Description` heading, carrying none of the markers the prompt tells the
    model to treat as incomplete.
    """
    ok, text, _complete = _kubectl_snapshot(args, config)
    if ok:
        return text
    return f"{UNAVAILABLE_MARKER} {_unavailable_reason(text)}"


def _unavailable_reason(text: str) -> str:
    """The one line worth showing a reader from a failed kubectl read."""
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return lines[-1].strip()[:300] if lines else "kubectl reported no reason"


# `Optional[RunnableConfig]`, not `RunnableConfig | None`: with `from __future__ import annotations` LangGraph sees a
# string and injects the run config only for the spellings it lists (tests/test_workflow_config_injection.py).
async def context_fetcher(state: AgentState, config: Optional[RunnableConfig] = None) -> dict:  # noqa: UP045
    """Pre-fetch pod list and warning events in parallel before coordinator runs.

    A namespace-bound session (an autonomous investigation) reads its own namespace, as its own identity: the
    cluster-wide listing is outside what that identity may read, and outside what the session is for.
    """
    session_id = state.get("session_id", "-")
    bound = ((config or {}).get("configurable") or {}).get("bound_namespace")
    scope = ["-n", str(bound)] if bound else ["--all-namespaces"]
    await emit(session_id, StatusEvent(
        phase="snapshot",
        message="Fetching cluster snapshot…",
        session_id=session_id,
    ))

    (pods_ok, pods_out, pods_complete), (events_ok, events_out, events_complete) = \
        await asyncio.gather(
            asyncio.to_thread(_kubectl_snapshot, ["get", "pods", *scope], config),
            asyncio.to_thread(_kubectl_snapshot, [
                "get", "events", *scope,
                "--sort-by=.lastTimestamp",
                "--field-selector=type=Warning",
            ], config),
        )
    read_failed = not (pods_ok and events_ok)
    snapshot_complete = pods_complete and events_complete

    parts = ["## Cluster Snapshot"]
    if pods_ok:
        parts.append(f"### Live Pod State\n```\n{pods_out.strip()}\n```")
    else:
        # Never print kubectl's stderr under a heading that claims it is pod state.
        parts.append(
            "### Live Pod State\n**UNAVAILABLE — the cluster read failed.** "
            f"kubectl said: `{_unavailable_reason(pods_out)}`\n\n"
            "This is not zero pods; it is unknown. Do not answer questions about "
            "what is running from this snapshot."
        )

    if not events_ok:
        parts.append(
            "### Warning Events\n**UNAVAILABLE — the cluster read failed.** "
            f"kubectl said: `{_unavailable_reason(events_out)}`\n\n"
            "This is not an absence of warnings; it is unknown."
        )
    elif not events_out.strip() or "No resources found" in events_out:
        parts.append("### Warning Events\n(none — cluster appears healthy)")
    else:
        parts.append(f"### Warning Events (most recent)\n```\n{events_out.strip()}\n```")

    cluster_snapshot = "\n\n".join(parts)

    # ── Snapshot health scan ──────────────────────────────────────────────────
    has_issues, has_warnings, pod_count = _scan_snapshot(
        pods_out, events_out, pods_ok=pods_ok, events_ok=events_ok)

    # ── Playbook trigger matching ─────────────────────────────────────────────
    matched_playbooks: list[str] = []
    if settings.PLAYBOOKS_ENABLED:
        try:
            from app.agent.playbooks import match_playbooks
            # Matching against stderr fires playbooks on the text of an error.
            matched_playbooks = match_playbooks(
                pods_out if pods_ok else "", events_out if events_ok else "")
        except Exception as exc:
            logger.warning(f"context_fetcher: playbook matching failed: {exc}")

    # Resolve cluster identity (cached for the process lifetime).
    try:
        from app.cluster_id import get_cluster_id
        cluster_id = get_cluster_id()
    except Exception as exc:
        logger.warning(f"context_fetcher: cluster_id resolution failed: {exc}")
        cluster_id = "unknown"

    logger.info(
        "context_fetcher: snapshot_complete",
        extra={
            "session_id": session_id,
            "snapshot_chars": len(cluster_snapshot),
            "snapshot_pod_count": pod_count,
            "snapshot_has_issues": has_issues,
            "snapshot_has_warnings": has_warnings,
            "snapshot_read_failed": read_failed,
            "snapshot_complete": snapshot_complete,
            "matched_playbooks": matched_playbooks,
            "cluster_id": cluster_id,
        },
    )

    return {
        "cluster_snapshot": cluster_snapshot,
        "snapshot_has_issues": has_issues,
        "snapshot_has_warnings": has_warnings,
        "snapshot_pod_count": pod_count,
        "snapshot_read_failed": read_failed,
        "snapshot_complete": snapshot_complete,
        "snapshot_built_at": time.time(),
        "matched_playbooks": matched_playbooks,
        "cluster_id": cluster_id,
    }
