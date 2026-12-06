import { ApiError, getJson } from "../api/client";
import type { WhoAmI } from "../api/types";

export type Auth =
  | { mode: "open"; role: string }
  | { mode: "signed-in"; role: string; key: string }
  | { mode: "signed-out"; error?: string }
  | { mode: "unreachable"; detail: string };

const REFUSED: Auth = { mode: "signed-out", error: "That key was not accepted." };

const whoami = (key: string | null) => getJson<WhoAmI>("/v1/auth/whoami", key);

function unreachable(error: unknown): Auth {
  return { mode: "unreachable", detail: error instanceof ApiError ? error.detail : "No answer from the server." };
}

/** Asked without a key first: a server that answers that has no keys, whatever the tab remembers. */
export async function resolveAuth(key: string | null): Promise<Auth> {
  try {
    return { mode: "open", role: (await whoami(null)).role };
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) return unreachable(error);
  }
  if (!key) return { mode: "signed-out" };
  if (!/^[\x21-\x7e]+$/.test(key)) return REFUSED; // cannot be sent in a header at all
  try {
    return { mode: "signed-in", role: (await whoami(key)).role, key };
  } catch (error) {
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) return REFUSED;
    return unreachable(error);
  }
}
