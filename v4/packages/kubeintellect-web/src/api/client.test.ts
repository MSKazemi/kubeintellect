import { beforeEach, describe, expect, test, vi } from "vitest";

import { ApiError, getJson, getReplay } from "./client";

const fetch = vi.fn();

beforeEach(() => {
  fetch.mockReset();
  vi.stubGlobal("fetch", fetch);
});

describe("getJson", () => {
  test("a refusal carries its status and the server's own words", async () => {
    fetch.mockResolvedValueOnce(new Response('{"detail":"dashboard keys cannot read this"}', { status: 403 }));
    await expect(getJson("/v1/x", "k")).rejects.toMatchObject({ status: 403, detail: "dashboard keys cannot read this" });
  });

  test("an answer that is not JSON is an error, never empty data", async () => {
    fetch.mockResolvedValueOnce(new Response("<html>proxy login</html>", { status: 200 }));
    await expect(getJson("/v1/x", null)).rejects.toBeInstanceOf(ApiError);
  });

  test("without a key no Authorization header is sent", async () => {
    fetch.mockResolvedValueOnce(new Response("{}"));
    await getJson("/v1/x", null);
    expect(fetch.mock.calls[0][1].headers.Authorization).toBeUndefined();
  });
});

describe("time limit", () => {
  test("a read that gets no answer fails instead of leaving old data looking current", async () => {
    vi.useFakeTimers();
    fetch.mockImplementationOnce(
      (_url: string, init: { signal: AbortSignal }) =>
        new Promise((_, reject) => init.signal.addEventListener("abort", () => reject(init.signal.reason))),
    );
    const pending = expect(getJson("/v1/x", null)).rejects.toThrow(/did not answer in time/);
    await vi.advanceTimersByTimeAsync(20_000);
    await pending;
    vi.useRealTimers();
  });
});

describe("getReplay", () => {
  test("returns the frames before [DONE]", async () => {
    fetch.mockResolvedValueOnce(new Response('data: {"type":"replay_meta"}\n\ndata: {"type":"tool_call"}\n\ndata: [DONE]\n\n'));
    expect((await getReplay("/v1/x", null)).map((f) => f.type)).toEqual(["replay_meta", "tool_call"]);
  });

  test("a replay that ends without [DONE] is an error, not a short replay", async () => {
    fetch.mockResolvedValueOnce(new Response('data: {"type":"replay_meta"}\n\n'));
    await expect(getReplay("/v1/x", null)).rejects.toThrow(/cut off/);
  });

  test("a frame that cannot be read is an error, not a skipped step", async () => {
    fetch.mockResolvedValueOnce(new Response('data: {"type":"replay_meta"}\n\ndata: {oops\n\ndata: [DONE]\n\n'));
    await expect(getReplay("/v1/x", null)).rejects.toThrow(/could not be read/);
  });
});
