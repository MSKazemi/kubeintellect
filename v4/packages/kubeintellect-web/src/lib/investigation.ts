/** Reading one session, keeping "nothing there", "removed" and "could not be read" apart. */
import { ApiError, errorText, type Frame, getJson, getReplay } from "../api/client";
import type { Postmortem, StoredAnswer } from "../api/types";

export const isSessionId = (id: string) => id !== "" && id !== "." && id !== ".." && !/[/\\?#]/.test(id);

export type Replay =
  | { kind: "found"; source: "durable" | "memory"; chain: "valid" | "invalid" | "not-verified" | "not-applicable"; frames: Frame[]; note?: string }
  | { kind: "none" | "removed" | "unknown" | "forbidden"; reason: string };

const statusOf = (error: unknown) => (error instanceof ApiError ? error.status : -1);

/** A dead key is the whole app's business, not this screen's. */
function passOnSignOut(error: unknown) {
  if (statusOf(error) === 401) throw error;
}

export async function loadReplay(id: string, key: string | null, signal?: AbortSignal): Promise<Replay> {
  const path = encodeURIComponent(id);
  let durable: unknown;
  try {
    const frames = await getReplay(`/v1/episodes/${path}/replay`, key, signal);
    const meta = frames.find((f) => f.type === "replay_meta");
    if (!meta) return { kind: "unknown", reason: "The replay came without its header." };
    const chain = meta.chain_verified !== true ? "not-verified" : meta.chain_valid === true ? "valid" : "invalid";
    return { kind: "found", source: "durable", chain, frames };
  } catch (error) {
    passOnSignOut(error);
    if (statusOf(error) === 409) return { kind: "removed", reason: errorText(error) };
    if (statusOf(error) === 403) return { kind: "forbidden", reason: errorText(error) };
    if (statusOf(error) !== 404 && statusOf(error) !== 503) return { kind: "unknown", reason: errorText(error) };
    durable = error;
  }
  const durableFailed = statusOf(durable) === 503;
  try {
    const frames = await getReplay(`/v1/events/replay/${path}`, key, signal);
    const note = durableFailed ? "The durable record could not be read." : undefined;
    return { kind: "found", source: "memory", chain: "not-applicable", frames, note };
  } catch (error) {
    passOnSignOut(error);
    if (statusOf(error) === 403) return { kind: "forbidden", reason: errorText(error) };
    if (statusOf(error) !== 404) return { kind: "unknown", reason: errorText(error) };
    if (durableFailed) {
      return {
        kind: "unknown",
        reason: `The durable record could not be read (${errorText(durable)}), and this server's memory holds nothing for the session.`,
      };
    }
    return { kind: "none", reason: "Neither the durable record nor this server's memory holds anything for this session." };
  }
}

export interface Evidence {
  n: number;
  type: "call" | "result" | "error" | "approval" | "capture" | "gap" | "outcome" | "check";
  title: string;
  text: string;
  /** The reader should not pass over this one. */
  alert?: boolean;
}

const DECIDERS = new Set(["superadmin", "admin", "operator"]);
const HIDDEN = "Not shown to a read-only key.";

/** The grounding check's results (`app/cortex/verify.py`): the title, and whether it needs the reader's attention. */
const CHECKS: Record<string, [string, boolean]> = {
  grounded: ["Claims checked against the evidence: all supported", false],
  partial: ["Claims checked against the evidence: some are only partly supported", true],
  unsupported: ["Claims checked against the evidence: at least one is not supported", true],
  errored: ["The claim check could not run", true],
  skipped: ["No claim needed checking", false],
};

const str = (value: unknown) => (typeof value === "string" ? value : value == null ? "" : JSON.stringify(value));

const words = (command: string) => command.split(/\s+/).filter((w) => w && w !== "kubectl" && !w.startsWith("--context"));

/** The server may add `kubectl` or a namespace to the command it asks about, so one side contains the other. */
function sameChange(a: string, b: string): boolean {
  const [x, y] = [words(a), words(b)];
  const inside = (small: string[], large: string[]) => small.every((w) => large.includes(w));
  return x.length > 0 && y.length > 0 && (inside(x, y) || inside(y, x));
}

export function evidenceFrom(frames: Frame[], role: string): Evidence[] {
  const decides = DECIDERS.has(role);
  const asked = decides ? [] : frames.filter((f) => f.type === "hitl_request").map((f) => str(f.command));
  // A change appears as the request for approval and also as the call that raised it.
  const shown = (command: string) => (asked.some((change) => sameChange(command, change)) ? HIDDEN : command);

  const entry = (frame: Frame): Omit<Evidence, "n"> | null => {
    switch (frame.type) {
      case "tool_call":
        return { type: "call", title: `Called ${str(frame.tool)}`, text: shown(str(frame.command)) };
      case "tool_result":
        return { type: "result", title: `${str(frame.tool)} returned (may be shortened)`, text: str(frame.output) };
      case "error":
        return { type: "error", title: "Error", text: str(frame.error) };
      case "hitl_request": {
        const lines = [str(frame.command)];
        if (frame.cluster) lines.push(`Cluster: ${str(frame.cluster)}`);
        if (frame.stdin_yaml) lines.push("The YAML of this change is not shown here.");
        return { type: "approval", title: `Approval requested (${str(frame.risk_level)} risk)`, text: decides ? lines.join("\n") : HIDDEN };
      }
      case "rollback_point": {
        const restore = frame.restorable === true ? "restorable" : frame.restorable === false ? "not restorable" : "restorability unknown";
        return { type: "capture", title: `State captured before a change (${restore})`, text: shown(str(frame.command)) };
      }
      case "autonomy_outcome": {
        const outcome = str(frame.outcome);
        const waiting = str(frame.pending_command) || str(frame.command);
        const lines = [str(frame.error)];
        if (frame.ended) lines.push(`The session ended: ${str(frame.ended).replace(/_/g, " ")}`);
        if (waiting) lines.push(`Left waiting for approval: ${decides ? waiting : HIDDEN}`);
        return {
          type: "outcome",
          title: `Automatic investigation ended: ${outcome.replace(/_/g, " ")}`,
          text: lines.filter(Boolean).join("\n"),
          alert: outcome !== "fixed" && outcome !== "unknown",
        };
      }
      case "ground_check": {
        const [title, alert] = CHECKS[str(frame.status)] ?? [`Claim check: ${str(frame.status)}`, true];
        return { type: "check", title, text: "", alert };
      }
      case "recorder_gap":
        return { type: "gap", title: "Records were lost here", text: str(frame.message) || `${str(frame.dropped)} events lost: ${str(frame.reason)}` };
      default:
        return null;
    }
  };

  return frames.flatMap((frame) => entry(frame) ?? []).map((e, index) => ({ n: index + 1, ...e }));
}

export type Conclusion =
  | { kind: "answer"; text: string; question: string | null; redactionChanged: boolean }
  | { kind: "waiting" }
  | { kind: "unfinished" }
  | { kind: "summary"; text: string }
  | { kind: "nothing" }
  | { kind: "unreadable" };

export async function loadConclusion(id: string, key: string | null, signal?: AbortSignal): Promise<Conclusion> {
  const path = encodeURIComponent(id);
  let answerFailed = false;
  try {
    const stored = await getJson<StoredAnswer>(`/v1/sessions/${path}/answer`, key, signal);
    if (stored.status === "awaiting_approval") return { kind: "waiting" };
    if (stored.status === "unfinished") return { kind: "unfinished" };
    if (stored.status === "answered" && stored.answer) {
      return { kind: "answer", text: stored.answer, question: stored.question ?? null, redactionChanged: !!stored.redaction_changed };
    }
  } catch (error) {
    passOnSignOut(error);
    answerFailed = statusOf(error) !== 404;
  }
  try {
    // narrative=false: opening a page must never spend model tokens.
    const report = await getJson<Postmortem>(`/v1/episodes/${path}/postmortem?narrative=false&format=json`, key, signal);
    const summary = report.root_cause || report.worked?.find((line) => line.startsWith("outcome:"));
    if (summary) return { kind: "summary", text: summary };
    if (report.recorder_available === false || report.enrichment_failed?.length) return { kind: "unreadable" };
  } catch (error) {
    passOnSignOut(error);
    // A switched-off report is a 404 too, but nothing was looked at.
    if (statusOf(error) !== 404 || /disabled/i.test(errorText(error))) return { kind: "unreadable" };
  }
  return answerFailed ? { kind: "unreadable" } : { kind: "nothing" };
}
