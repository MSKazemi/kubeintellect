"""`kq findings` — list recent detector firings from the sensorium.

Findings are produced with zero LLM tokens by the compiled detector engine
(playbook `detect:` predicates evaluated against the watch stream).

Usage:
  kq findings [--limit N]
"""
from __future__ import annotations

import sys
import time
import uuid

from rich.markup import escape
from rich.table import Table

from kube_q.cli.safe_output import SafeConsole
from kube_q.core.config import load_config
from kube_q.core.transport import build_headers, explain, make_client
from kube_q.invocation import as_invoked


def run(argv: list[str]) -> int:
    if argv and argv[0] in ("-h", "--help"):
        print(as_invoked(__doc__ or ""))
        return 0
    limit = 100
    if len(argv) == 2 and argv[0] == "--limit":
        try:
            limit = int(argv[1])
        except ValueError:
            print(as_invoked(__doc__ or ""))
            return 2
    elif argv:
        print(as_invoked(__doc__ or ""))
        return 2

    cfg = load_config()
    console = SafeConsole()
    url = f"{cfg.url.rstrip('/')}/v1/findings"
    headers = build_headers(cfg.api_key, "findings", str(uuid.uuid4()))

    try:
        with make_client(None, timeout=cfg.timeout) as client:
            response = client.get(url, headers=headers, params={"limit": limit})
            response.raise_for_status()
            data = response.json()
    except Exception as exc:
        console.print(f"[red]Findings fetch failed:[/red] {escape(explain(exc))}")
        return 1

    state = data.get("sensorium")
    if state == "disabled":
        # `disabled` covers four unrelated situations — switched off, no compiled
        # detectors, a FAILED start, and a leader-election standby. Printing "disabled"
        # for all four states a cause as fact, and for the last two it is false: a
        # crashed sensorium is an outage, and a standby replica is behaving correctly
        # while another replica does the perceiving. The server sends the sentence that
        # names which one; say that instead of guessing.
        reason = data.get("sensorium_reason")
        if reason:
            console.print(f"[yellow]Sensorium is not perceiving[/yellow] — {escape(str(reason))}")
        else:
            # A server older than `sensorium_reason` cannot say which of the four it is,
            # and neither can we. Say that, rather than picking the likeliest cause.
            console.print(
                "[yellow]Sensorium is not perceiving[/yellow] — this server does not "
                "report why, so an empty result here does NOT mean the cluster is healthy."
            )
        return 0
    if state != "active":
        # No watch stream is connected, so an empty list is "not watching", not
        # "nothing wrong". Never print the reassuring green line here.
        console.print(
            f"[red]Sensorium is not watching[/red] (state: {escape(str(state))}) — "
            "an empty result here does NOT mean the cluster is healthy."
        )
        for st in data.get("streams", []):
            mark = "stopped" if st.get("stopped") else "reconnecting"
            console.print(
                f"  [yellow]•[/yellow] {escape(str(st.get('name', '?')))}: {mark}"
                f" — {escape(str(st.get('last_error') or 'no reason recorded'))}"
            )
        if not data.get("streams"):
            console.print("  [yellow]•[/yellow] no watch streams have started yet")

    # `predictive` is an independent claim from `sensorium`: the watch stream can be
    # connected while Prometheus is unreachable, in which case no anticipatory
    # (ADR-010) detector *could* have fired. Blind is not clear.
    predictive = data.get("predictive")
    if predictive == "blind":
        console.print(
            "[red]Predictive detection is blind[/red] — Prometheus could not be queried, "
            "so no predicted finding could have fired."
        )
        why = escape(str(data.get("predictive_error") or "no reason recorded"))
        console.print(f"  [yellow]•[/yellow] {why}")

    # Same rule for the instant PromQL predicates (#20): a query that could not run is not a
    # condition that does not hold. Older servers omit the field, which reads as not blind.
    promql = data.get("promql")
    if promql == "blind":
        console.print(
            "[red]PromQL detection is blind[/red] — a detector query could not be evaluated, "
            "so a metric-side finding may not have fired."
        )
        why = escape(str(data.get("promql_error") or "no reason recorded"))
        console.print(f"  [yellow]•[/yellow] {why}")

    # `active` needs only one connected stream. The others may be refused or still retrying.
    down = (
        [st for st in data.get("streams") or [] if not st.get("connected", True)]
        if state == "active" else []
    )
    if down:
        console.print(
            f"[red]Part of the cluster is not being watched[/red] — {len(down)} watch "
            "stream(s) are not connected, so findings may be missing."
        )
        for st in down:
            console.print(
                f"  [yellow]•[/yellow] {escape(str(st.get('name', '?')))}: "
                f"{escape(str(st.get('last_error') or 'no reason recorded'))}"
            )

    # A third, independent way to be blind while looking connected: the watch stream is up and
    # the queue behind it overflowed. `_enqueue` sheds the OLDEST observation rather than applying
    # backpressure to `kubectl`, so the loss is silent by design at the point it happens and
    # `shed_total` is the only record of it. A detector that would have fired on a dropped
    # observation did not fire, which means an empty list is not an all-clear and a NON-empty one
    # is not a complete list either — hence this prints above the table too, not only instead of it.
    queue = data.get("queue") or {}
    shed = int(queue.get("shed_total") or 0)
    if shed:
        console.print(
            f"[red]Perception is lossy[/red] — the sensorium dropped {shed} observation(s) "
            "before any detector saw them, so a finding that should have fired may be missing."
        )
        console.print(
            f"  [yellow]•[/yellow] observation queue high-water "
            f"{escape(str(queue.get('high_water', 'not reported')))}"
        )

    # Everything else the server knows it cannot see. Some of it, a namespace scope for one,
    # cannot be worked out from the fields above. Older servers do not send the list.
    gaps = [str(g) for g in data.get("gaps") or []] if state == "active" else []
    if gaps:
        console.print("[yellow]The server reports gaps in detection[/yellow]:")
        for gap in gaps:
            console.print(f"  [yellow]•[/yellow] {escape(gap)}")

    findings = data.get("findings", [])
    if not findings:
        # One line, composed from every caveat that holds. The green all-clear is the ONLY
        # branch that claims nothing is wrong, so it must be unreachable whenever any of the
        # three blindnesses is in play — that is the invariant, not the wording.
        caveats = []
        if down:
            caveats.append(f"{len(down)} watch stream(s) are not connected")
        if predictive == "blind":
            caveats.append("predictive detection is blind")
        if promql == "blind":
            caveats.append("PromQL detection is blind")
        elif promql == "starting":
            caveats.append("PromQL detection has not completed its first evaluation")
        if shed:
            caveats.append(f"{shed} observation(s) were dropped unseen")
        if gaps and not caveats:
            caveats.append(f"the server reports {len(gaps)} gap(s) in detection")
        if state == "active" and not caveats:
            console.print(
                f"[green]No findings[/green] · {data.get('detectors', '?')} detectors watching"
            )
        elif state == "active":
            # Watching, but half-blind — say what is and is not covered.
            console.print(
                f"[yellow]No findings[/yellow] · {data.get('detectors', '?')} detectors watching, "
                f"but {' and '.join(caveats)} — this is not an all-clear."
            )
        return 0

    table = Table(title=f"Findings ({len(findings)})")
    table.add_column("fired", style="dim")
    table.add_column("playbook", style="cyan")
    table.add_column("namespace")
    table.add_column("object")
    table.add_column("evidence")
    for f in findings:
        fired = time.strftime("%H:%M:%S", time.localtime(f.get("fired_at", 0)))
        evidence = escape(str(f.get("evidence", ""))[:70])
        # Predicted (anticipatory, ADR-010) findings are flagged inline so the
        # table keeps its column layout.
        if f.get("severity") == "predicted":
            eta = f.get("eta_minutes")
            eta_txt = f" ~{eta:.0f}m" if eta is not None else ""
            evidence = f"[magenta]⚠ predicted{eta_txt}[/magenta] " + evidence
        table.add_row(
            fired,
            escape(str(f.get("playbook", "?"))),
            escape(str(f.get("namespace", ""))),
            escape(str(f.get("object", ""))),
            evidence,
        )
    console.print(table)
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
