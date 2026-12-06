import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import { AuthContext } from "../auth/context";
import { Now } from "./Now";

const finding = (id: string, t: number, severity = "warning") => ({
  id, playbook: "CrashLoopBackOff", namespace: "shop", object: "web-1", severity, first_seen: t, fired_at: t,
  evidence: "restarted 5 times",
});
const investigation = (over: object) => ({
  at: 100, namespace: "shop", summary: "looked at web-1", outcome: "report_only", verified: null, playbooks: [], session_id: "auto-a", ...over,
});

let findings: object;
let digest: object;
let failing: boolean;
const fetch = vi.fn();

beforeEach(() => {
  failing = false;
  findings = { sensorium: "active", gap_count: 0, gaps: [], streams: [], queue: { shed_total: 0 }, findings: [finding("a", 1), finding("b", 2)] };
  digest = { degraded_reasons: [], auto_investigations: [], rollback_points: [] };
  fetch.mockReset();
  fetch.mockImplementation(async (url: string) => {
    if (failing) return new Response('{"detail":"down"}', { status: 503 });
    if (url.startsWith("/v1/findings")) return new Response(JSON.stringify(findings));
    if (url.startsWith("/v1/digest")) return new Response(JSON.stringify(digest));
    return new Response(JSON.stringify({ recorder: { enabled: true, state: "ready" }, memory: { enabled: true, healthy: true, state: "ready" } }));
  });
  vi.stubGlobal("fetch", fetch);
});

async function show() {
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={{ role: "operator", key: "k", open: false, signOut: () => {} }}>
        <MemoryRouter basename="/ui" initialEntries={["/ui/"]}>
          <Now />
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  await screen.findByRole("heading", { level: 1, name: /held by this server|incomplete|could not/ });
  return client;
}

const block = (name: string) => within(screen.getByRole("region", { name }));

describe("Now", () => {
  test("every detection held is asked for, not only the default page", async () => {
    await show();
    expect(fetch.mock.calls.map((c) => c[0])).toContain("/v1/findings?limit=500");
  });

  test("a failed refetch keeps the rows and says they are old", async () => {
    const client = await show();
    failing = true;
    await act(() => client.refetchQueries());
    expect(await block("Recent detections").findByText(/Could not refresh\. Showing what was read at/)).toBeVisible();
    expect(block("Recent detections").getByText(/web-1/)).toBeVisible();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("1 detection, and the picture is incomplete");
  });

  test("a read that never succeeded shows no list at all", async () => {
    failing = true;
    await show();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Detections could not be read");
    expect(block("Recent detections").queryByText(/No detections held/)).toBeNull();
  });

  test("a repeated detection leads to the investigation that was opened for it", async () => {
    await show();
    expect(block("Recent detections").getByRole("link")).toHaveAttribute("href", "/ui/investigations/auto-a");
    expect(block("Recent detections").getByText("Held in memory: a server restart empties this list.")).toBeVisible();
  });

  test("a prediction is marked as one", async () => {
    findings = { ...findings, findings: [finding("p", 3, "predicted")] };
    await show();
    expect(block("Recent detections").getByText("Predicted")).toBeVisible();
  });

  test("an investigation without a session has no link, and no conclusion is said so", async () => {
    digest = { ...digest, auto_investigations: [investigation({ session_id: null, outcome: "no_conclusion" })] };
    await show();
    expect(block("Automatic investigations").getByText("No conclusion recorded")).toBeVisible();
    expect(block("Automatic investigations").queryByRole("link")).toBeNull();
  });

  test.each([
    [true, "Verified"],
    [false, "Checked after the change: problems still seen"],
    [null, "Verification not recorded"],
  ])("verified %s reads as %s", async (verified, words) => {
    digest = { ...digest, auto_investigations: [investigation({ verified })] };
    await show();
    expect(block("Automatic investigations").getByText(words)).toBeVisible();
    expect(block("Automatic investigations").getByRole("link")).toHaveAttribute("href", "/ui/investigations/auto-a");
  });

  test("captured state is not presented as changes made", async () => {
    const point = { at: 100, rollback_id: "r1", command: "kubectl scale deploy/web --replicas=3", capture_notes: [] };
    digest = { ...digest, rollback_points: [{ ...point, restorable: false }, { ...point, rollback_id: "r2", restorable: null }] };
    await show();
    expect(block("State captured before changes").getByText("Not restorable")).toBeVisible();
    expect(block("State captured before changes").getByText("Restorability unknown")).toBeVisible();
  });

  test("an empty record with gaps does not read as nothing having happened", async () => {
    digest = { ...digest, degraded_reasons: ["the server is in SQLite mode"] };
    await show();
    expect(screen.getByText("the server is in SQLite mode")).toBeVisible();
    expect(block("Automatic investigations").getByText(/does not show that none ran/)).toBeVisible();
  });

  test("the page never claims more than the server knows", async () => {
    findings = { ...findings, findings: [] };
    await show();
    expect(screen.getByText("Changes waiting for approval are not listed here yet.")).toBeVisible();
    expect(document.body.textContent).not.toMatch(/all clear|open problem|healthy/i);
  });

  test("an investigation the digest names is the one a detection leads to", async () => {
    digest = { degraded_reasons: [], rollback_points: [], auto_investigations: [investigation({ session_id: "auto-b" })] };
    await show();
    expect(await block("Recent detections").findByRole("link")).toHaveAttribute("href", "/ui/investigations/auto-b");
  });

  test("a change that was checked and did not hold is not called merely unverified", async () => {
    digest = { degraded_reasons: [], rollback_points: [], auto_investigations: [investigation({ outcome: "partial", verified: false })] };
    await show();
    expect(await block("Automatic investigations").findByText("Checked after the change: problems still seen")).toBeVisible();
  });

  test("a lost record is never reported as nothing having happened", async () => {
    fetch.mockImplementation(async (url: string) => {
      if (url.startsWith("/v1/findings")) return new Response(JSON.stringify(findings));
      if (url.startsWith("/v1/digest")) return new Response(JSON.stringify(digest));
      return new Response(JSON.stringify({ recorder: { enabled: true, state: "ready", lost_while_down: 2 } }));
    });
    await show();
    expect(await block("Automatic investigations").findByText(/this does not show that none ran/)).toBeVisible();
  });

  test("a change of the headline is announced without moving focus", async () => {
    await show();
    expect(screen.getByRole("heading", { level: 1 })).toHaveAttribute("aria-live", "polite");
  });
});
