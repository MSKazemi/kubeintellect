/** What the Now screen may claim, worked out from what was actually read. */
import type { Digest, Finding, FindingsResponse, Health } from "../api/types";

export type Read<T> = { data?: T; readAt?: number; error?: string };

export interface DetectionRow {
  playbook: string;
  namespace: string;
  object: string;
  severity: string;
  predicted: boolean;
  count: number;
  firstSeen: number;
  lastSeen: number;
  latestId: string;
  /** The firing whose session holds the investigation; a repeat soon after opens none. */
  investigationId: string;
  evidence: string;
  etaMinutes: number | null;
}

/** The watchtower opens one investigation per problem and object in this long (watchtower.py). */
const INVESTIGATION_COOLDOWN_SECONDS = 1800;

/** The newest firing that the digest names as investigated, or that the cooldown let through. */
function investigated(inOrder: Finding[], named: ReadonlySet<string>): string {
  let openedAt = -Infinity;
  let found = inOrder[0].id;
  for (const finding of inOrder) {
    const opens = finding.fired_at - openedAt >= INVESTIGATION_COOLDOWN_SECONDS;
    if (opens) openedAt = finding.fired_at;
    if (opens || named.has(`auto-${finding.id}`)) found = finding.id;
  }
  return found;
}

export function groupDetections(findings: Finding[], named: ReadonlySet<string> = new Set()): DetectionRow[] {
  const groups = new Map<string, Finding[]>();
  for (const finding of findings) {
    const key = JSON.stringify([finding.playbook, finding.namespace, finding.object]);
    groups.set(key, [...(groups.get(key) ?? []), finding]);
  }
  return [...groups.values()]
    .map((group) => {
      const inOrder = [...group].sort((a, b) => a.fired_at - b.fired_at);
      const latest = inOrder[inOrder.length - 1];
      // A prediction made after a real failure must not relabel the failure.
      const happened = inOrder.filter((f) => f.severity !== "predicted").at(-1);
      const shown = happened ?? latest;
      return {
        playbook: latest.playbook,
        namespace: latest.namespace,
        object: latest.object,
        severity: shown.severity,
        predicted: !happened,
        count: group.length,
        firstSeen: Math.min(...group.map((f) => f.first_seen)),
        lastSeen: latest.fired_at,
        latestId: latest.id,
        investigationId: investigated(inOrder, named),
        evidence: shown.evidence,
        etaMinutes: happened ? null : (latest.eta_minutes ?? null),
      };
    })
    .sort((a, b) => b.lastSeen - a.lastSeen);
}

/** Why the flight recorder's record of what happened may have holes. */
export function recorderGaps(health: Read<Health>): string[] {
  const reasons: string[] = [];
  if (health.error) reasons.push(`Server status could not be ${health.data ? "refreshed" : "read"}: ${health.error}`);
  if (!health.data) return reasons;
  const recorder = health.data.recorder;
  if (recorder?.state !== "ready") reasons.push(`The flight recorder is not recording (${recorder?.state ?? "not reported"}).`);
  else if (recorder.lost_while_down) reasons.push(`The flight recorder lost ${recorder.lost_while_down} events while it was down.`);
  return reasons;
}

export function headline(findings: Read<FindingsResponse>, digest: Read<Digest>, health: Read<Health>) {
  const reasons: string[] = [];
  const held = findings.data;
  if (held) {
    reasons.push(...held.gaps);
    if (held.gaps.length === 0 && held.sensorium !== "active") reasons.push(`The sensorium is ${held.sensorium}.`);
    if (held.gaps.length === 0 && held.gap_count !== 0) reasons.push("The server reports gaps without describing them.");
  }
  if (findings.error) reasons.push(`Detections could not be ${held ? "refreshed" : "read"}: ${findings.error}`);
  if (digest.data) reasons.push(...digest.data.degraded_reasons);
  if (digest.error) {
    reasons.push(`The record of the last 24 hours could not be ${digest.data ? "refreshed" : "read"}: ${digest.error}`);
  }
  const serverGaps = recorderGaps(health);
  reasons.push(...serverGaps);
  const unique = [...new Set(reasons)];

  if (!held && findings.error) return { text: "Detections could not be read", complete: false, reasons: unique };
  if (!held || (!digest.data && !digest.error) || (!health.data && !health.error)) return { text: "Reading…", complete: false, reasons: unique };

  const complete =
    !findings.error && !digest.error && held.sensorium === "active" && held.gap_count === 0 &&
    digest.data?.degraded_reasons.length === 0 && serverGaps.length === 0;
  const count = groupDetections(held.findings).length;
  const counted = `${count} ${count === 1 ? "detection" : "detections"}`;
  const text = complete
    ? count === 0 ? "No detections held by this server" : `${counted} held by this server`
    : count === 0 ? "Nothing detected, but the picture is incomplete" : `${counted}, and the picture is incomplete`;
  return { text, complete, reasons: unique };
}

export interface CoverageRow {
  label: string;
  value: string;
  level: "ok" | "attention" | "unknown";
}

const row = (label: string, value: string, level: CoverageRow["level"]): CoverageRow => ({ label, value, level });

/** A source whose last read failed tells us nothing about now. */
const current = <T,>(read: Read<T>) => (read.error ? undefined : read.data);

function watching(findings: FindingsResponse | undefined): CoverageRow {
  const label = "Cluster watching";
  if (!findings) return row(label, "Unknown", "unknown");
  if (findings.sensorium !== "active") return row(label, `Not watching (${findings.sensorium})`, "attention");
  const down = findings.streams.filter((s) => !s.connected).length;
  if (down) return row(label, `Watching, ${down} of ${findings.streams.length} streams down`, "attention");
  return row(label, "Watching", "ok");
}

function instrument(label: string, state: string | undefined, answering: string): CoverageRow {
  if (state === "active") return row(label, answering, "ok");
  if (state === "off") return row(label, "Switched off", "unknown");
  if (state === "blind") return row(label, "Blind: a query could not run", "attention");
  if (state === "starting") return row(label, "Not run yet", "attention");
  return row(label, state ?? "Not reported", "unknown");
}

function dropped(findings: FindingsResponse | undefined): CoverageRow {
  const label = "Observations";
  if (!findings) return row(label, "Unknown", "unknown");
  if (findings.queue.shed_total > 0) return row(label, `${findings.queue.shed_total} dropped`, "attention");
  return findings.sensorium === "active" ? row(label, "None dropped", "ok") : row(label, "None counted", "unknown");
}

function recorder(health: Health | undefined): CoverageRow {
  const label = "Flight recorder";
  const status = health?.recorder;
  if (!status) return row(label, "Unknown", "unknown");
  if (status.state !== "ready") return row(label, `Not recording (${status.state})`, "attention");
  if (status.lost_while_down) return row(label, `Recording; ${status.lost_while_down} events were lost earlier`, "attention");
  return row(label, "Recording", "ok");
}

function memory(health: Health | undefined): CoverageRow {
  const label = "Memory";
  const status = health?.memory;
  if (!status) return row(label, "Unknown", "unknown");
  // `enabled` only says a database answered; `healthy` says nothing is observably wrong, which the
  // server also reports for a memory that is switched off. Working needs both.
  if (status.enabled) return status.healthy ? row(label, "Working", "ok") : row(label, "Not working as expected", "attention");
  return status.healthy ? row(label, `Off (${status.state})`, "unknown") : row(label, `Not running (${status.state})`, "attention");
}

export function coverage(findings: Read<FindingsResponse>, _digest: Read<Digest>, health: Read<Health>): CoverageRow[] {
  const seen = current(findings);
  const server = current(health);
  return [
    watching(seen),
    seen ? instrument("Predicted failures", seen.predictive, "Watching") : row("Predicted failures", "Unknown", "unknown"),
    seen ? instrument("Metric queries", seen.promql, "Answering") : row("Metric queries", "Unknown", "unknown"),
    dropped(seen),
    recorder(server),
    memory(server),
    // The server keeps no record of whether logs can be reached, so nothing may be claimed.
    row("Logs", "Not checked", "unknown"),
  ];
}
