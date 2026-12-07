import { beforeEach, describe, expect, test, vi } from "vitest";

import { evidenceFrom, isSessionId, loadConclusion, loadReplay } from "./investigation";

const res = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const sse = (...frames: object[]) => new Response([...frames.map((f) => `data: ${JSON.stringify(f)}\n\n`), "data: [DONE]\n\n"].join(""));
const fetch = vi.fn();

beforeEach(() => {
  fetch.mockReset();
  vi.stubGlobal("fetch", fetch);
});

describe("isSessionId", () => {
  test.each(["..", ".", "a/b", "a\\b", "a?x", "a#x", ""])("%j is not a session id", (id) => expect(isSessionId(id)).toBe(false));
  test.each(["auto-fnd-1.v2", "my session 1"])("%j is one", (id) => expect(isSessionId(id)).toBe(true));
});

describe("an unfinished turn", () => {
  test("is said to be unfinished, and no older summary stands in for it", async () => {
    fetch.mockResolvedValueOnce(res(200, { status: "unfinished", question: "q", answer: null }));
    expect(await loadConclusion("s1", null)).toEqual({ kind: "unfinished" });
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});

describe("loadReplay", () => {
  test.each([
    [{ chain_verified: true, chain_valid: true }, "valid"],
    [{ chain_verified: true, chain_valid: false }, "invalid"],
    [{ chain_verified: false, chain_valid: true }, "not-verified"],
    [{}, "not-verified"],
  ])("durable meta %j reads as %s", async (meta, chain) => {
    fetch.mockResolvedValueOnce(sse({ type: "replay_meta", ...meta }, { type: "tool_call", tool: "t" }));
    expect(await loadReplay("s1", null)).toMatchObject({ kind: "found", source: "durable", chain });
  });

  test("records removed is reported, never replaced by memory", async () => {
    fetch.mockResolvedValueOnce(res(409, { detail: "removed" }));
    expect(await loadReplay("s1", null)).toEqual({ kind: "removed", reason: "removed" });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test("recorder down and nothing in memory is 'cannot tell', not 'nothing'", async () => {
    fetch.mockResolvedValueOnce(res(503, { detail: "off" })).mockResolvedValueOnce(res(404, {}));
    expect((await loadReplay("s1", null)).kind).toBe("unknown");
  });

  test("recorder down and memory present is labelled as memory", async () => {
    fetch.mockResolvedValueOnce(res(503, {})).mockResolvedValueOnce(sse({ type: "replay_meta", durable: false }));
    expect(await loadReplay("s1", null)).toMatchObject({
      kind: "found", source: "memory", chain: "not-applicable", note: "The durable record could not be read.",
    });
    expect(fetch.mock.calls[1][0]).toBe("/v1/events/replay/s1");
  });

  test("no record anywhere", async () => {
    fetch.mockResolvedValueOnce(res(404, {})).mockResolvedValueOnce(res(404, {}));
    expect((await loadReplay("s1", null)).kind).toBe("none");
  });

  test("a refused key is said to be refused", async () => {
    fetch.mockResolvedValueOnce(res(403, {}));
    expect((await loadReplay("s1", null)).kind).toBe("forbidden");
  });

  test("a key that is no longer accepted is thrown, so the app signs out", async () => {
    fetch.mockResolvedValueOnce(res(401, {}));
    await expect(loadReplay("s1", "k")).rejects.toMatchObject({ status: 401 });
  });
});

describe("evidenceFrom", () => {
  const frames = [
    { type: "replay_meta" },
    { type: "tool_call", tool: "run_kubectl", command: "get pods -n shop" },
    { type: "tool_result", tool: "run_kubectl", output: "web 0/1" },
    { type: "token", content: "..." },
    { type: "tool_call", tool: "run_kubectl", command: "scale deploy/web --replicas=3 -n shop" },
    { type: "hitl_request", risk_level: "high", command: "kubectl scale deploy/web --replicas=3 -n shop", stdin_yaml: "password: p" },
    { type: "rollback_point", command: "kubectl scale deploy/web --replicas=3 -n shop", restorable: false, pre_state: ["secret-yaml"] },
    { type: "recorder_gap", dropped: 2, message: "2 events were lost" },
    { type: "error", error: "boom" },
    { type: "final" },
  ];

  test("entries are numbered in order and only what happened is listed", () => {
    const entries = evidenceFrom(frames, "admin");
    expect(entries.map((e) => [e.n, e.type])).toEqual([
      [1, "call"], [2, "result"], [3, "call"], [4, "approval"], [5, "capture"], [6, "gap"], [7, "error"],
    ]);
    expect(entries[1].title).toMatch(/\(may be shortened\)$/);
  });

  test("no one is shown the YAML or the captured state", () => {
    const text = JSON.stringify(evidenceFrom(frames, "admin"));
    expect(text).not.toContain("password: p");
    expect(text).not.toContain("secret-yaml");
  });

  test("a read-only key is not shown the change waiting for approval, in either place", () => {
    const entries = evidenceFrom(frames.slice(0, 6), "readonly");
    expect(JSON.stringify(entries)).not.toContain("replicas=3");
    expect(entries[0].text).toContain("get pods -n shop");
  });

  test("an unknown role is treated as read-only", () => {
    expect(JSON.stringify(evidenceFrom(frames.slice(0, 6), "something-new"))).not.toContain("replicas=3");
  });
});

describe("evidenceFrom: how an automatic investigation ended", () => {
  const change = "kubectl patch deploy web -n shop -p x";

  test("a failed fix is listed, with the change left waiting", () => {
    const [entry] = evidenceFrom([{ type: "autonomy_outcome", outcome: "not_fixed", command: change }], "operator");
    expect(entry).toMatchObject({ type: "outcome", title: "Automatic investigation ended: not fixed", alert: true });
    expect(entry.text).toContain(`Left waiting for approval: ${change}`);
  });

  test("a read-only key is not shown the change in either field", () => {
    const frames = [
      { type: "autonomy_outcome", outcome: "fixed", ended: "needs_approval", pending_command: change },
      { type: "autonomy_outcome", outcome: "needs_approval", command: change },
    ];
    const entries = evidenceFrom(frames, "readonly");
    expect(entries).toHaveLength(2);
    expect(JSON.stringify(entries)).not.toContain("patch deploy");
    expect(entries[0].alert).toBe(false);
  });

  test.each([
    ["grounded", "Claims checked against the evidence: all supported", false],
    ["partial", "Claims checked against the evidence: some are only partly supported", true],
    ["unsupported", "Claims checked against the evidence: at least one is not supported", true],
    ["errored", "The claim check could not run", true],
    ["skipped", "No claim needed checking", false],
    ["something-new", "Claim check: something-new", true],
  ])("a %s claim check is listed", (status, title, alert) => {
    expect(evidenceFrom([{ type: "ground_check", status }], "readonly")).toEqual([{ n: 1, type: "check", title, text: "", alert }]);
  });
});

describe("loadConclusion", () => {
  test("the stored answer is returned with whether it was changed", async () => {
    fetch.mockResolvedValueOnce(res(200, { status: "answered", answer: "OOM", question: "why", redaction_changed: true }));
    expect(await loadConclusion("s1", null)).toEqual({ kind: "answer", text: "OOM", question: "why", redactionChanged: true });
  });

  test("a paused session is said to be waiting", async () => {
    fetch.mockResolvedValueOnce(res(200, { status: "awaiting_approval" }));
    expect(await loadConclusion("s1", null)).toEqual({ kind: "waiting" });
  });

  test("reading a conclusion never asks for a model narrative", async () => {
    fetch.mockResolvedValueOnce(res(404, {})).mockResolvedValueOnce(res(200, { root_cause: "OOM", worked: [], recorder_available: true }));
    expect(await loadConclusion("s1", null)).toEqual({ kind: "summary", text: "OOM" });
    expect(fetch.mock.calls[1][0]).toContain("narrative=false");
  });

  test("without a root cause the recorded outcome is the summary", async () => {
    fetch
      .mockResolvedValueOnce(res(200, { status: "no_answer" }))
      .mockResolvedValueOnce(res(200, { root_cause: null, worked: ["[#3] x", "outcome: report_only (report_only)"], recorder_available: true }));
    expect(await loadConclusion("s1", null)).toEqual({ kind: "summary", text: "outcome: report_only (report_only)" });
  });

  test("nothing stored anywhere", async () => {
    fetch.mockResolvedValueOnce(res(404, {})).mockResolvedValueOnce(res(404, { detail: "no recorded episode" }));
    expect((await loadConclusion("s1", null)).kind).toBe("nothing");
  });

  test.each([
    ["an unreadable conversation", res(503, {}), res(404, {})],
    ["an unreadable recorder", res(404, {}), res(200, { recorder_available: false, worked: [] })],
    ["an unreadable episode store", res(404, {}), res(200, { recorder_available: true, worked: [], enrichment_failed: ["x"] })],
    ["postmortems switched off", res(404, {}), res(404, { detail: "Postmortems are disabled." })],
  ])("%s is not 'nothing stored'", async (_name, answer, postmortem) => {
    fetch.mockResolvedValueOnce(answer).mockResolvedValueOnce(postmortem);
    expect((await loadConclusion("s1", null)).kind).toBe("unreadable");
  });
});
