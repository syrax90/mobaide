/**
 * WebSocket URL assembly.
 *
 * Two routes exist: the user-events channel of the relay, and the secure
 * channel to an agent. The first is pinned byte-for-byte by
 * `tests/protocol_fixtures/relay/relay_mapping.json`. iOS wins where the two
 * mobile clients differ: it trims trailing slashes off the base URL, Android
 * does not.
 *
 * The web SPA is same-origin with the relay (WEB-02), so callers pass
 * `window.location.origin` as the base and never a remote host.
 */

function trimTrailingSlashes(value: string): string {
  let end = value.length;
  while (end > 0 && value[end - 1] === '/') end -= 1;
  return value.slice(0, end);
}

function stripScheme(base: string): string {
  if (base.startsWith('https://')) return base.slice('https://'.length);
  if (base.startsWith('http://')) return base.slice('http://'.length);
  return base;
}

export interface WebSocketUrlSpec {
  /** Origin the SPA is served from, e.g. `https://app.mobaide.com`. */
  base: string;
  /** Relay path with no leading slash, already percent-encoded. */
  path: string;
  token: string;
}

/**
 * Assemble the full `ws(s)://…?token=…` URL of a relay channel.
 *
 * The token is appended **raw**. `URLSearchParams` would percent-encode `+`
 * and `=` in a base64url-ish JWT and the server would reject it, so this is
 * deliberate string concatenation.
 */
export function buildWebSocketUrl(spec: WebSocketUrlSpec): string {
  const base = trimTrailingSlashes(spec.base);
  const scheme = base.startsWith('https') ? 'wss' : 'ws';
  const url = `${scheme}://${stripScheme(base)}/${spec.path}`;
  const separator = url.includes('?') ? '&' : '?';
  return `${url}${separator}token=${spec.token}`;
}

export interface SecureWebSocketUrlSpec {
  base: string;
  agentId: string;
  /** The purpose name of the contract: `session_io`, `events`, … */
  purpose: string;
  /** For `session_io` only. */
  sessionId?: string;
  token: string;
}

/**
 * The one route to an agent (PROTOCOL.md "Secure channel relay route"). The IDs
 * are percent-encoded here; the token is appended raw, as in
 * {@link buildWebSocketUrl}.
 */
export function buildSecureWebSocketUrl(spec: SecureWebSocketUrlSpec): string {
  const base = trimTrailingSlashes(spec.base);
  const scheme = base.startsWith('https') ? 'wss' : 'ws';
  const path = `relay/ws/secure/${encodeURIComponent(spec.agentId)}/${spec.purpose}`;
  const session =
    spec.sessionId === undefined || spec.sessionId === ''
      ? ''
      : `&session_id=${encodeURIComponent(spec.sessionId)}`;
  return `${scheme}://${stripScheme(base)}/${path}?token=${spec.token}${session}`;
}
