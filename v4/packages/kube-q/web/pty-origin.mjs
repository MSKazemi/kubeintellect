/**
 * pty-origin.mjs — which web pages may open a PTY WebSocket.
 *
 * Browsers send `Origin` on a WebSocket handshake and apply no same-origin rule of their own,
 * so any page the user visits can connect to the terminal. Without PTY_AUTH_TOKEN the server
 * must refuse pages it did not serve. Used by server.mjs and pty-server.mjs.
 */

/**
 * @param {Record<string, string | string[] | undefined>} headers  upgrade request headers
 * @param {object}   options
 * @param {string}   options.token       PTY_AUTH_TOKEN; a foreign page cannot know it
 * @param {string[]} options.allowed     extra origins, e.g. "https://kq.example.com"
 * @param {boolean}  options.ignorePort  dev setup: page and PTY server use different ports
 * @returns {boolean}
 */
export function originAllowed(headers, { token = "", allowed = [], ignorePort = false } = {}) {
  const origin = headers.origin;
  if (!origin) return true; // not a browser
  if (token) return true; // the token check decides
  if (allowed.includes(origin)) return true;

  let page;
  try {
    page = new URL(origin);
  } catch {
    return false; // "null" (sandboxed frame, file://) and garbage
  }

  // A browser cannot set either header from a page, so both name the server it reached.
  return [headers.host, headers["x-forwarded-host"]].some(value => {
    const host = String(value ?? "").split(",")[0].trim();
    if (!host) return false;
    try {
      const target = new URL(`${page.protocol}//${host}`);
      return ignorePort ? target.hostname === page.hostname : target.host === page.host;
    } catch {
      return false;
    }
  });
}

/** PTY_ALLOWED_ORIGINS: comma-separated origins. */
export function parseOrigins(value) {
  return String(value ?? "").split(",").map(s => s.trim().replace(/\/+$/, "")).filter(Boolean);
}
