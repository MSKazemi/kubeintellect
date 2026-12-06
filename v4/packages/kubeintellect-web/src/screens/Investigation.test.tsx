import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import { AuthContext } from "../auth/context";
import { Investigation } from "./Investigation";

const sse = (...frames: object[]) => new Response([...frames.map((f) => `data: ${JSON.stringify(f)}\n\n`), "data: [DONE]\n\n"].join(""));
const fetch = vi.fn();
let meta: object;
let replayStatus: number;

beforeEach(() => {
  meta = { chain_verified: true, chain_valid: true };
  replayStatus = 200;
  fetch.mockReset();
  fetch.mockImplementation(async (url: string) => {
    if (url.endsWith("/answer")) {
      return new Response(JSON.stringify({ status: "answered", answer: "The **limit** is too low.", question: "why?", redaction_changed: true }));
    }
    if (url.includes("/v1/events/")) return new Response("{}", { status: 404 });
    if (replayStatus !== 200) return new Response('{"detail":"refused"}', { status: replayStatus });
    return sse({ type: "replay_meta", ...meta }, { type: "tool_call", tool: "run_kubectl", command: "get pods" },
      { type: "tool_result", tool: "run_kubectl", output: "web 0/1" });
  });
  vi.stubGlobal("fetch", fetch);
});

function show(path: string) {
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={{ role: "operator", key: "k", open: false, signOut: () => {} }}>
        <MemoryRouter basename="/ui" initialEntries={[path]}>
          <Routes>
            <Route path="/investigations" element={<Investigation />} />
            <Route path="/investigations/:sessionId" element={<Investigation />} />
          </Routes>
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  return client;
}

describe("Investigation", () => {
  test.each([
    [{ chain_verified: true, chain_valid: true }, "Record verified intact"],
    [{ chain_verified: true, chain_valid: false }, "Record does NOT match its chain"],
    [{ chain_verified: false, chain_valid: false }, "Record not verified"],
  ])("chain %j says %s", async (given, words) => {
    meta = given;
    show("/ui/investigations/s1");
    expect(await screen.findByText(words)).toBeVisible();
  });

  test("evidence is numbered in order and the answer is labelled", async () => {
    show("/ui/investigations/s1");
    const evidence = within(await screen.findByRole("region", { name: "Evidence" }));
    const items = await evidence.findAllByRole("listitem");
    expect(items.map((i) => i.textContent?.slice(0, 2))).toEqual(["1.", "2."]);
    expect(await screen.findByText("From the stored conversation, not part of the tamper-evident record.")).toBeVisible();
    expect(screen.getByText("Some text was removed to protect secrets.")).toBeVisible();
    expect(screen.getByText("limit").tagName).toBe("STRONG");
  });

  test("records that exist only in memory are said to be so", async () => {
    replayStatus = 503;
    fetch.mockImplementation(async (url: string) => {
      if (url.includes("/v1/episodes/s1/replay")) return new Response("{}", { status: 503 });
      if (url.includes("/v1/events/")) return sse({ type: "replay_meta", durable: false });
      return new Response("{}", { status: 404 });
    });
    show("/ui/investigations/s1");
    expect(await screen.findByText("From this server's memory only: not a durable record")).toBeVisible();
    expect(screen.getByText("The durable record could not be read.")).toBeVisible();
  });

  test("a key that may not read investigations is told so", async () => {
    replayStatus = 403;
    show("/ui/investigations/s1");
    expect(await screen.findByText("This key cannot read investigations.")).toBeVisible();
  });

  test("a failed re-read keeps the evidence and says it is old", async () => {
    const client = show("/ui/investigations/s1");
    expect(await screen.findByText("Record verified intact")).toBeVisible();
    replayStatus = 500;
    await act(() => client.refetchQueries());
    const evidence = within(screen.getByRole("region", { name: "Evidence" }));
    expect(await evidence.findByText(/Could not refresh/)).toBeVisible();
    expect(evidence.getByText("web 0/1")).toBeVisible();
  });

  test("an invalid id from the address bar asks the server nothing", async () => {
    show("/ui/investigations/a%3Fx");
    expect(await screen.findByText("That is not a session id.")).toBeVisible();
    expect(fetch).not.toHaveBeenCalled();
  });

  test("opening by session ID goes to the encoded id", async () => {
    show("/ui/investigations");
    await userEvent.type(screen.getByLabelText("Session ID"), "my session 1");
    await userEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(await screen.findByText("Record verified intact")).toBeVisible();
    expect(fetch.mock.calls.map((c) => c[0])).toContain("/v1/episodes/my%20session%201/replay");
  });
});
