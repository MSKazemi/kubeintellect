"""Incident replay: show a synthetic incident without any backend.

Pure Python with no Gradio import, so the Space can wire it in (`gr.Dropdown` + `gr.Markdown`).
Every rendered replay carries a banner saying it is a synthetic replay: it is neither a live
cluster nor a model answer.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

# The Hub dataset plus hand-authored Space extensions, shipped beside this file.
DATA = Path(__file__).parent / "incidents.jsonl"

BANNER = (
    "> **SYNTHETIC REPLAY** — hand-written template output, not a live cluster and not a "
    "model answer. Nothing here was run against a real system."
)

_FENCE = {"kubectl": "console", "promql": "promql", "logql": "logql"}


def load_incidents(path: Path = DATA) -> list[dict]:
    """Read the dataset. Raises if absent: a replay of nothing must not look like a result."""
    if not path.exists():
        raise FileNotFoundError(f"incident dataset not found: {path}")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        raise ValueError(f"incident dataset is empty: {path}")
    return rows


def choices(rows: list[dict]) -> list[tuple[str, str]]:
    """(label, id) pairs for a dropdown, grouped by fault class.

    The number at the end of the id is in the label: a fault class can repeat a workload.
    """
    return [
        (f"{r['fault_class']} · {r['workload']}/{r['namespace']} · #{r['id'].rsplit('-', 1)[1]}", r["id"])
        for r in rows
    ]


def _plain(value: str) -> str:
    """Render incident prose as literal text, never as Markdown or HTML instructions."""
    escaped = html.escape(" ".join(value.splitlines()), quote=False)
    return "".join("\\" + char if char in r"\`*_{}[]()#+.!|~-" else char for char in escaped)


def _code(language: str, value: str) -> list[str]:
    """Keep arbitrary log and command text inside a literal fenced block."""
    longest = max((len(run) for run in re.findall("`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}{language}", value, fence]


def render_replay(row: dict) -> str:
    """Markdown transcript of one incident: question, evidence, diagnosis, gated fix."""
    parts = [BANNER, "", f"**Question:** {_plain(row['question'])}", ""]
    if "initial_state" in row:
        parts += ["### Initial state", _plain(row["initial_state"]), ""]
    parts.append("### Evidence gathered (read-only)")
    for ev in row["evidence"]:
        label = {"kubectl": "kubectl", "promql": "Prometheus", "logql": "Loki"}[ev["tool"]]
        parts += [f"**{label}**", *_code(_FENCE[ev["tool"]], ev["query"]),
                  *_code("text", ev["output"])]
    fix = row["proposed_fix"]
    parts += [
        "### Diagnosis", _plain(row["root_cause"]), "",
        "### Proposed fix (a change to the cluster)",
        f"{_plain(fix['action'])}:", *_code("console", fix["command"]),
        "_Not executed. On a real deployment a `readonly` key cannot run it, and other roles "
        "are asked to approve it unless auto-approval is turned on._",
    ]
    if "verification" in row:
        verification = row["verification"]
        parts += ["", "### Proposed verification (read-only; not executed)",
                  *_code("console", verification["query"]), _plain(verification["expected"])]
    if "provenance" in row:
        parts += ["", f"**Provenance:** {_plain(row['provenance'])}"]
    return "\n".join(parts)


def replay(incident_id: str, path: Path = DATA) -> str:
    for row in load_incidents(path):
        if row["id"] == incident_id:
            return render_replay(row)
    raise KeyError(f"unknown incident id: {incident_id!r}")
