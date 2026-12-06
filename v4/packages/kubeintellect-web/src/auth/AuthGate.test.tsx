import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { getJson } from "../api/client";
import { createQueryClient } from "../api/queryClient";
import { AuthGate, useAuth } from "./AuthGate";

const res = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const fetch = vi.fn();
let keyWorks: boolean;
let serverHasKeys: boolean;

beforeEach(() => {
  keyWorks = true;
  serverHasKeys = true;
  fetch.mockReset();
  fetch.mockImplementation(async (url: string, init?: { headers?: Record<string, string> }) => {
    const sent = init?.headers?.Authorization;
    if (serverHasKeys && (sent !== "Bearer k1" || !keyWorks)) return res(401, {});
    if (url === "/v1/auth/whoami") return res(200, { role: serverHasKeys ? "operator" : "admin" });
    return res(200, { value: "secret-row" });
  });
  vi.stubGlobal("fetch", fetch);
});

function Child() {
  const auth = useAuth();
  const query = useQuery({ queryKey: ["row"], queryFn: () => getJson<{ value: string }>("/v1/x", auth.key) });
  return (
    <>
      <p>{query.data?.value}</p>
      <p>role {auth.role}</p>
      <button onClick={() => void query.refetch()}>again</button>
      <button onClick={auth.signOut}>leave</button>
    </>
  );
}

function show() {
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <AuthGate>
        <Child />
      </AuthGate>
    </QueryClientProvider>,
  );
  return client;
}

describe("AuthGate", () => {
  test("open mode shows the permanent warning", async () => {
    serverHasKeys = false;
    show();
    expect(
      await screen.findByText("This server has no API keys. Anyone who can reach it has admin access."),
    ).toBeVisible();
  });

  test("a typed key signs in and is kept for this tab only", async () => {
    show();
    await userEvent.type(await screen.findByLabelText("API key"), "  k1  ");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("role operator")).toBeVisible();
    expect(sessionStorage.getItem("ki.apiKey")).toBe("k1");
    expect(localStorage.length).toBe(0);
  });

  test("signing out forgets the key and what was read with it", async () => {
    sessionStorage.setItem("ki.apiKey", "k1");
    const client = show();
    expect(await screen.findByText("secret-row")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "leave" }));
    expect(await screen.findByLabelText("API key")).toBeVisible();
    expect(sessionStorage.getItem("ki.apiKey")).toBeNull();
    expect(client.getQueryCache().getAll()).toHaveLength(0);
  });

  test("a key that stops working returns to sign-in and drops what was shown", async () => {
    sessionStorage.setItem("ki.apiKey", "k1");
    const client = show();
    expect(await screen.findByText("secret-row")).toBeVisible();
    keyWorks = false;
    await userEvent.click(screen.getByRole("button", { name: "again" }));
    expect(await screen.findByLabelText("API key")).toBeVisible();
    expect(screen.queryByText("secret-row")).toBeNull();
    expect(sessionStorage.getItem("ki.apiKey")).toBeNull();
    expect(client.getQueryCache().getAll()).toHaveLength(0);
    expect(localStorage.length).toBe(0);
  });

  test("a server that cannot be reached offers to try again and keeps the key", async () => {
    sessionStorage.setItem("ki.apiKey", "k1");
    fetch.mockImplementationOnce(async () => {
      throw new TypeError("down");
    });
    show();
    expect(await screen.findByText("The server could not be reached.")).toBeVisible();
    expect(sessionStorage.getItem("ki.apiKey")).toBe("k1");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("role operator")).toBeVisible();
  });
});
