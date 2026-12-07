import { type QueryClient, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button, Form, Input, Label, TextField } from "react-aria-components";
import { useNavigate, useParams } from "react-router";

import { ApiError } from "../api/client";
import { useRead } from "../api/useRead";
import { useAuth } from "../auth/context";
import { Block, Empty } from "../components/Block";
import { SafeText } from "../components/SafeText";
import { type Conclusion, evidenceFrom, isSessionId, loadConclusion, loadReplay, type Replay } from "../lib/investigation";
import { plainMarkers } from "../lib/text";

const NOT_AN_ID = "That is not a session id.";

const CHAIN = {
  valid: { words: "Record verified intact", tone: "text-ok" },
  invalid: { words: "Record does NOT match its chain", tone: "text-critical" },
  "not-verified": { words: "Record not verified", tone: "text-warning" },
  "not-applicable": { words: "From this server's memory only: not a durable record", tone: "text-warning" },
};

const MISSING = {
  none: "No record was found.",
  removed: "The records of this session were removed.",
  unknown: "Whether there is a record cannot be told.",
  forbidden: "This key cannot read investigations.",
};

const Line = ({ children }: { children: React.ReactNode }) => <p className="border-t border-line px-5 py-4">{children}</p>;

function OpenById() {
  const navigate = useNavigate();
  const [id, setId] = useState("");
  const [refused, setRefused] = useState(false);
  return (
    <Form
      className="panel flex flex-wrap items-end gap-3 p-5"
      onSubmit={(event) => {
        event.preventDefault();
        const wanted = id.trim();
        if (!isSessionId(wanted)) return setRefused(true);
        setRefused(false);
        void navigate(`/investigations/${encodeURIComponent(wanted)}`);
      }}
    >
      <TextField value={id} onChange={setId} className="flex min-w-0 flex-1 basis-64 flex-col gap-1">
        <Label className="font-medium">Session ID</Label>
        <Input className="field w-full" autoComplete="off" spellCheck={false} />
      </TextField>
      <Button type="submit" className="button-primary">
        Open
      </Button>
      {refused && (
        <p role="alert" className="basis-full text-critical">
          {NOT_AN_ID}
        </p>
      )}
    </Form>
  );
}

function ConclusionBody({ conclusion }: { conclusion: Conclusion }) {
  switch (conclusion.kind) {
    case "answer":
      return (
        <div className="flex flex-col gap-3 border-t border-line px-5 py-4">
          <p className="text-sm text-muted">From the stored conversation, not part of the tamper-evident record.</p>
          {conclusion.redactionChanged && <p className="text-sm text-warning">Some text was removed to protect secrets.</p>}
          {conclusion.question && (
            <details>
              <summary className="min-h-11 cursor-pointer py-3 font-medium">What was asked</summary>
              <p className="output">{plainMarkers(conclusion.question)}</p>
            </details>
          )}
          <SafeText markdown={conclusion.text} />
        </div>
      );
    case "summary":
      return (
        <div className="flex flex-col gap-2 border-t border-line px-5 py-4">
          <h3 className="font-semibold">Short recorded summary</h3>
          <p className="break-words whitespace-pre-wrap">{conclusion.text}</p>
        </div>
      );
    case "waiting":
      return <Line>This investigation stopped at a change waiting for approval.</Line>;
    case "unfinished":
      return <Line>This investigation has not finished: it is still running, or it stopped early. No answer is shown.</Line>;
    case "nothing":
      return <Line>No answer text is stored for this investigation.</Line>;
    case "unreadable":
      return <Line>The answer could not be read.</Line>;
  }
}

function EvidenceBody({ replay, role }: { replay: Replay; role: string }) {
  if (replay.kind !== "found") {
    return (
      <div className="flex flex-col gap-1 border-t border-line px-5 py-4">
        <p className="font-semibold">{MISSING[replay.kind]}</p>
        <p className="text-muted break-words">{replay.reason}</p>
      </div>
    );
  }
  const chain = CHAIN[replay.chain];
  const entries = evidenceFrom(replay.frames, role);
  return (
    <>
      <div className="border-t border-line px-5 py-3">
        <p className={`font-semibold ${chain.tone}`}>{chain.words}</p>
        {replay.note && <p className="text-warning">{replay.note}</p>}
      </div>
      {entries.length === 0 && <Empty>The record holds no tool calls.</Empty>}
      <ol>
        {entries.map((entry) => (
          <li key={entry.n} className="flex flex-col gap-2 border-t border-line px-5 py-4">
            <p className={`font-medium ${entry.type === "error" || entry.type === "gap" || entry.alert ? "text-critical" : ""}`}>
              <span>{entry.n}.</span> {entry.title}
            </p>
            {entry.text && <pre className="output">{entry.text}</pre>}
          </li>
        ))}
      </ol>
    </>
  );
}

/** A re-read that failed must not replace what an earlier read showed. */
function keeping<T extends { kind: string }>(client: QueryClient, queryKey: string[], result: T, failure: T["kind"], reason: string): T {
  const before = client.getQueryData<T>(queryKey);
  if (result.kind === failure && before && before.kind !== failure) throw new ApiError(0, reason);
  return result;
}

function Session({ id }: { id: string }) {
  const { key, role } = useAuth();
  const client = useQueryClient();
  const replayKey = ["replay", id];
  const conclusionKey = ["conclusion", id];
  const replay = useRead<Replay>(replayKey, async (signal) => {
    const result = await loadReplay(id, key, signal);
    return keeping(client, replayKey, result, "unknown", result.kind === "unknown" ? result.reason : "");
  });
  const conclusion = useRead<Conclusion>(conclusionKey, async (signal) =>
    keeping(client, conclusionKey, await loadConclusion(id, key, signal), "unreadable", "The answer could not be read."),
  );

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="min-w-0 font-mono break-all">{id}</p>
        <Button
          className="button-quiet"
          onPress={() => {
            void client.invalidateQueries({ queryKey: replayKey });
            void client.invalidateQueries({ queryKey: conclusionKey });
          }}
        >
          Read again
        </Button>
      </div>
      {replay.data?.kind === "forbidden" ? (
        <p className="panel p-5 font-semibold">{MISSING.forbidden}</p>
      ) : (
        <>
          <Block title="Conclusion" read={conclusion}>
            {(data) => <ConclusionBody conclusion={data} />}
          </Block>
          <Block title="Evidence" read={replay}>
            {(data) => <EvidenceBody replay={data} role={role} />}
          </Block>
        </>
      )}
    </>
  );
}

export function Investigation() {
  const { sessionId } = useParams();
  const valid = sessionId !== undefined && isSessionId(sessionId);
  return (
    <main className="mx-auto flex max-w-5xl flex-col gap-6 px-4 py-8 sm:px-6">
      <h1 className="text-3xl font-semibold">Investigation</h1>
      {sessionId !== undefined && !valid && (
        <p role="alert" className="font-semibold text-critical">
          {NOT_AN_ID}
        </p>
      )}
      {valid && <Session key={sessionId} id={sessionId} />}
      <OpenById />
    </main>
  );
}
