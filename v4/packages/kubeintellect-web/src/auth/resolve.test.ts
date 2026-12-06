import { beforeEach, describe, expect, test, vi } from "vitest";

import { resolveAuth } from "./resolve";

const res = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
const fetch = vi.fn();

beforeEach(() => {
  fetch.mockReset();
  vi.stubGlobal("fetch", fetch);
});

describe("resolveAuth", () => {
  test("no keys on the server means open mode", async () => {
    fetch.mockResolvedValueOnce(res(200, { role: "admin" }));
    expect(await resolveAuth(null)).toEqual({ mode: "open", role: "admin" });
  });

  test("a server with keys asks for one without calling it an error", async () => {
    fetch.mockResolvedValueOnce(res(401, {}));
    expect(await resolveAuth(null)).toEqual({ mode: "signed-out" });
  });

  test("a wrong key is refused", async () => {
    fetch.mockResolvedValueOnce(res(401, {})).mockResolvedValueOnce(res(401, {}));
    expect(await resolveAuth("bad")).toEqual({ mode: "signed-out", error: "That key was not accepted." });
  });

  test("a good key signs in and travels only in the header", async () => {
    fetch.mockResolvedValueOnce(res(401, {})).mockResolvedValueOnce(res(200, { role: "readonly" }));
    expect(await resolveAuth("k1")).toEqual({ mode: "signed-in", role: "readonly", key: "k1" });
    const [url, init] = fetch.mock.calls[1];
    expect(url).toBe("/v1/auth/whoami");
    expect(init.headers.Authorization).toBe("Bearer k1");
  });

  test("text that cannot travel in a header is refused, not reported as an outage", async () => {
    fetch.mockResolvedValueOnce(res(401, {}));
    expect(await resolveAuth("ki-é")).toEqual({ mode: "signed-out", error: "That key was not accepted." });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test("a server that cannot be reached is not 'signed out'", async () => {
    fetch.mockRejectedValueOnce(new TypeError("down"));
    expect((await resolveAuth(null)).mode).toBe("unreachable");
  });

  test("a server that answers with a failure is not 'signed out' either", async () => {
    fetch.mockResolvedValueOnce(res(503, { detail: "starting" }));
    expect(await resolveAuth("k1")).toEqual({ mode: "unreachable", detail: "starting" });
  });
});
