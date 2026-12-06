/** Reading the KubeIntellect API. The key travels only in the Authorization header. */

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export const errorText = (error: unknown) => (error instanceof ApiError ? error.detail : "No answer from the server.");

export type Frame = { type: string } & Record<string, unknown>;

/** A read with no limit can hang forever, and polling waits for it: the page would keep looking current. */
const READ_LIMIT_MS = 20_000;

async function timed<R>(signal: AbortSignal | undefined, read: (signal: AbortSignal) => Promise<R>): Promise<R> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new ApiError(0, "The server did not answer in time.")), READ_LIMIT_MS);
  const cancel = () => controller.abort(signal?.reason);
  signal?.addEventListener("abort", cancel, { once: true });
  try {
    return await read(controller.signal);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", cancel);
  }
}

async function send(path: string, key: string | null, signal: AbortSignal): Promise<Response> {
  const headers: Record<string, string> = key ? { Authorization: `Bearer ${key}` } : {};
  const response = await fetch(path, { headers, signal, cache: "no-store" });
  if (response.ok) return response;
  let detail = `The server answered ${response.status}.`;
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    // A refusal without a readable body keeps the status sentence.
  }
  throw new ApiError(response.status, detail);
}

export function getJson<T>(path: string, key: string | null, signal?: AbortSignal): Promise<T> {
  return timed(signal, async (limited) => {
    const response = await send(path, key, limited);
    try {
      return (await response.json()) as T;
    } catch {
      throw limited.aborted ? limited.reason : new ApiError(response.status, "The server's answer could not be read.");
    }
  });
}

/** A finished replay stream. A stream that stops early or holds an unreadable frame is an error. */
export function getReplay(path: string, key: string | null, signal?: AbortSignal): Promise<Frame[]> {
  return timed(signal, async (limited) => {
    const response = await send(path, key, limited);
    const frames: Frame[] = [];
    for (const line of (await response.text()).split("\n")) {
      if (!line.startsWith("data: ")) continue;
      const data = line.slice("data: ".length).trim();
      if (data === "[DONE]") return frames;
      try {
        frames.push(JSON.parse(data) as Frame);
      } catch {
        throw new ApiError(response.status, "Part of the replay could not be read.");
      }
    }
    throw new ApiError(response.status, "The replay was cut off before its end.");
  });
}
