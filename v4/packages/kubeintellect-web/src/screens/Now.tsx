import { Link } from "react-router";

import { getJson } from "../api/client";
import type { Digest, FindingsResponse, Health, Investigation, RollbackPoint } from "../api/types";
import { useRead } from "../api/useRead";
import { useAuth } from "../auth/context";
import { Block, Empty } from "../components/Block";
import { coverage, type CoverageRow, type DetectionRow, groupDetections, headline, recorderGaps } from "../lib/now";
import { when } from "../lib/time";

const SEVERITY: Record<string, { word: string; tone: string }> = {
  critical: { word: "Critical", tone: "text-critical" },
  warning: { word: "Warning", tone: "text-warning" },
  predicted: { word: "Predicted", tone: "text-accent" },
};

const sentence = (code: string) => (code.charAt(0).toUpperCase() + code.slice(1)).replaceAll("_", " ");

const outcomeText = (outcome: string | null) =>
  outcome === "no_conclusion" ? "No conclusion recorded" : outcome ? sentence(outcome) : "Outcome not recorded";

const verifiedText = (verified: boolean | null) =>
  // `false` is a re-check that ran and still found problems; one that did not run is `null`.
  verified === true ? "Verified" : verified === false ? "Checked after the change: problems still seen" : "Verification not recorded";

const restoreText = (restorable: boolean | null) =>
  restorable === true ? "Restorable" : restorable === false ? "Not restorable" : "Restorability unknown";

const RowShell = "flex flex-wrap items-center justify-between gap-3 border-t border-line px-5 py-4";

function Detection({ row }: { row: DetectionRow }) {
  const severity = SEVERITY[row.predicted ? "predicted" : row.severity] ?? { word: sentence(row.severity), tone: "text-muted" };
  return (
    <li className={RowShell}>
      <div className="min-w-0 flex-1 basis-80 break-words">
        <p className="font-semibold">
          <span className={severity.tone}>{severity.word}</span>
          <span>
            {" "}
            {row.playbook} on {row.object}
          </span>
        </p>
        <p className="text-muted">
          {row.namespace || "no namespace"}. {row.count === 1 ? "Seen once" : `Seen ${row.count} times`}, last {when(row.lastSeen)}.
          {row.etaMinutes !== null && ` Expected in about ${Math.round(row.etaMinutes)} minutes.`}
        </p>
        <p className="font-mono text-sm">{row.evidence}</p>
      </div>
      <Link to={`/investigations/${encodeURIComponent(`auto-${row.investigationId}`)}`} className="button-quiet">
        Look up investigation
      </Link>
    </li>
  );
}

function InvestigationRow({ item }: { item: Investigation }) {
  return (
    <li className={RowShell}>
      <div className="min-w-0 flex-1 basis-80 break-words">
        <p className="font-semibold">
          <span>{outcomeText(item.outcome)}</span>. <span>{verifiedText(item.verified)}</span>
        </p>
        <p>{item.summary}</p>
        <p className="text-muted">
          {item.namespace || "no namespace"}, {when(item.at)}
        </p>
      </div>
      {item.session_id && (
        <Link to={`/investigations/${encodeURIComponent(item.session_id)}`} className="button-quiet">
          Open investigation
        </Link>
      )}
    </li>
  );
}

function Capture({ point }: { point: RollbackPoint }) {
  return (
    <li className="border-t border-line px-5 py-4">
      <p className="font-semibold">
        <span className={point.restorable === true ? "text-ok" : "text-warning"}>{restoreText(point.restorable)}</span>
        <span className="font-normal text-muted"> {when(point.at)}</span>
      </p>
      <p className="font-mono text-sm break-all">{point.command}</p>
      {point.capture_notes.length > 0 && <p className="text-sm text-muted">{point.capture_notes.join("; ")}</p>}
    </li>
  );
}

const LEVEL: Record<CoverageRow["level"], string> = { ok: "text-ok-on-ink", attention: "text-warning-on-ink", unknown: "text-on-ink" };

export function Now() {
  const { key } = useAuth();
  const findings = useRead<FindingsResponse>(["findings"], (s) => getJson("/v1/findings?limit=500", key, s), 15_000);
  const digest = useRead<Digest>(["digest"], (s) => getJson("/v1/digest?hours=24", key, s), 60_000);
  const health = useRead<Health>(["health"], (s) => getJson("/healthz", key, s), 30_000);
  const top = headline(findings, digest, health);
  const recordHasGaps = !!digest.error || (digest.data?.degraded_reasons.length ?? 0) > 0 || recorderGaps(health).length > 0;
  const named = new Set(digest.data?.auto_investigations.flatMap((item) => item.session_id ?? []));
  const nothingRecorded = (what: string) =>
    recordHasGaps ? `None recorded, but the record has gaps (see above): this does not show that ${what}.` : "None recorded in the last 24 hours.";

  return (
    <div className="mx-auto flex max-w-[1392px] flex-wrap items-start gap-6 px-4 py-8 sm:px-6">
      <main className="flex min-w-0 flex-[999_1_600px] flex-col gap-6">
        {/* Announced when a re-read changes it: a screen-reader user must hear "incomplete" too. */}
        <h1 aria-live="polite" aria-atomic="true" className="max-w-[26ch] text-3xl leading-tight font-semibold">
          {top.text}
        </h1>
        {top.reasons.length > 0 && (
          <div className="rounded-lg border-2 border-ink bg-attention px-5 py-4">
            <h2 className="font-semibold">Why the picture is incomplete</h2>
            <ul className="list-disc pl-5 break-words">
              {top.reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          </div>
        )}
        <p className="text-muted">Changes waiting for approval are not listed here yet.</p>

        <Block title="Recent detections" read={findings} note="Held in memory: a server restart empties this list.">
          {(data) => {
            const rows = groupDetections(data.findings, named);
            if (rows.length === 0) return <Empty>No detections held. The coverage panel shows what could be seen.</Empty>;
            return (
              <ul>
                {rows.map((row) => (
                  <Detection key={row.latestId} row={row} />
                ))}
              </ul>
            );
          }}
        </Block>

        <Block title="Automatic investigations" read={digest} note="Last 24 hours.">
          {(data) =>
            data.auto_investigations.length === 0 ? (
              <Empty>{nothingRecorded("none ran")}</Empty>
            ) : (
              <ul>
                {[...data.auto_investigations].reverse().map((item, index) => (
                  <InvestigationRow key={`${item.session_id}-${item.at}-${index}`} item={item} />
                ))}
              </ul>
            )
          }
        </Block>

        <Block title="State captured before changes" read={digest} note="A capture does not show that the change ran or succeeded.">
          {(data) =>
            data.rollback_points.length === 0 ? (
              <Empty>{nothingRecorded("no change was made")}</Empty>
            ) : (
              <ul>
                {[...data.rollback_points].reverse().map((point) => (
                  <Capture key={`${point.rollback_id}-${point.at}`} point={point} />
                ))}
              </ul>
            )
          }
        </Block>
      </main>

      <aside aria-labelledby="coverage-title" className="flex min-w-0 flex-[1_1_320px] flex-col gap-3 rounded-lg bg-ink p-5 text-white">
        <h2 id="coverage-title" className="text-[17px] font-semibold">
          What can be seen right now
        </h2>
        <dl className="flex flex-col">
          {coverage(findings, digest, health).map((item) => (
            <div key={item.label} className="flex justify-between gap-3 border-t border-ink-line py-3">
              <dt>{item.label}</dt>
              <dd className={`text-right font-semibold break-words ${LEVEL[item.level]}`}>{item.value}</dd>
            </div>
          ))}
        </dl>
        {health.error && <p className="rounded-md bg-ink-soft p-3">Server status could not be read. {health.error}</p>}
        <p className="rounded-md bg-ink-soft p-3">A problem that shows only in logs would be missing from this page.</p>
      </aside>
    </div>
  );
}
