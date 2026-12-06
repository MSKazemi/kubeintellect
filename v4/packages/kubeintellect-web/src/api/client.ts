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

export type Frame = { type: string } & Record<string, unknown>;

async function send(path: string, key: string | null, signal?: AbortSignal): Promise<Response> {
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

export async function getJson<T>(path: string, key: string | null, signal?: AbortSignal): Promise<T> {
  const response = await send(path, key, signal);
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError(response.status, "The server's answer could not be read.");
  }
}

/** A finished replay stream. A stream that stops early or holds an unreadable frame is an error. */
export async function getReplay(path: string, key: string | null, signal?: AbortSignal): Promise<Frame[]> {
  const response = await send(path, key, signal);
  const text = await response.text();
  const frames: Frame[] = [];
  for (const line of text.split("\n")) {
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
}
