/**
 * Which links in chat output point at a dev server on the user's computer.
 * Android `PreviewLinks` and iOS `PreviewLinks` hold the same rule.
 */

/** The ports a preview can open (the agent refuses the others). */
export const PREVIEW_PORT_MIN = 1024;
export const PREVIEW_PORT_MAX = 65535;

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]', '0.0.0.0']);

/** Longest `path` the relay's launch route takes. */
const MAX_PATH_LENGTH = 2048;

export interface PreviewLink {
  port: number;
  /** Path and query in origin form, or null for `/`. */
  path: string | null;
}

export function isPreviewPort(port: number): boolean {
  return Number.isInteger(port) && port >= PREVIEW_PORT_MIN && port <= PREVIEW_PORT_MAX;
}

/**
 * The port in what the user typed, or null when it is not a whole number from
 * 1024 to 65535. Checked before any call, so the agent never sees it.
 */
export function parsePreviewPort(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d{1,5}$/.test(trimmed)) return null;
  const port = Number(trimmed);
  return isPreviewPort(port) ? port : null;
}

/**
 * The relay's rule for `path`: one leading `/`, printable ASCII, no space,
 * `#` or backslash, at most 2048 characters.
 */
function isOriginFormPath(path: string): boolean {
  if (!path.startsWith('/') || path.startsWith('//') || path.length > MAX_PATH_LENGTH) return false;
  for (let i = 0; i < path.length; i++) {
    const code = path.charCodeAt(i);
    if (code <= 0x20 || code >= 0x7f || code === 0x23 || code === 0x5c) return false;
  }
  return true;
}

/**
 * `http://localhost:<port>`, `http://127.0.0.1:<port>`, `http://[::1]:<port>`
 * or `http://0.0.0.0:<port>` with a port from 1024 to 65535; null for any
 * other link. A path the launch route would refuse opens the preview at `/`.
 */
export function matchPreviewLink(href: string): PreviewLink | null {
  let url: URL;
  try {
    url = new URL(href);
  } catch {
    return null;
  }
  if (url.protocol !== 'http:' || !LOOPBACK_HOSTS.has(url.hostname)) return null;
  if (url.username !== '' || url.password !== '' || url.port === '') return null;
  const port = Number(url.port);
  if (!isPreviewPort(port)) return null;
  const path = url.pathname + url.search;
  return { port, path: path === '/' || !isOriginFormPath(path) ? null : path };
}
