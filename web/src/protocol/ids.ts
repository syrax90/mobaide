/**
 * The IDs that the relay, a pairing code, a link or a notification can give.
 *
 * An ID is a value. It is checked where it enters, percent-encoded where it
 * goes into a path, and never read back out of a URL to decide anything. A
 * route that does not have exactly the expected shape is refused: it never
 * falls through to a plaintext path.
 */

const AGENT_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;
const USER_ID_PATTERN = AGENT_ID_PATTERN;
const MAX_SESSION_ID_BYTES = 255;
// "/", "?" and "#" change the shape of a path; a control character has no
// place in an ID.
const FORBIDDEN_IN_A_SESSION_ID = /[/?#\p{Cc}]/u;
const FORBIDDEN_IN_A_PATH_SEGMENT = /[/\\\p{Cc}]/u;

export function isValidAgentId(agentId: unknown): agentId is string {
  return typeof agentId === 'string' && AGENT_ID_PATTERN.test(agentId);
}

export function isValidSessionId(sessionId: unknown): sessionId is string {
  return (
    typeof sessionId === 'string' &&
    sessionId !== '' &&
    sessionId !== '.' &&
    sessionId !== '..' &&
    !FORBIDDEN_IN_A_SESSION_ID.test(sessionId) &&
    new TextEncoder().encode(sessionId).length <= MAX_SESSION_ID_BYTES
  );
}

/**
 * A user ID names where the keys of an account are stored. It has the same
 * alphabet as an agent ID. One that is missing, empty or outside that alphabet
 * means "no account": nothing is opened.
 */
export function isValidUserId(userId: unknown): userId is string {
  return typeof userId === 'string' && USER_ID_PATTERN.test(userId);
}

/**
 * The agent API path of a request to the proxy route of `agentId`, with its
 * escapes decoded: `/api/…`. `null` when the URL is not exactly
 * `/proxy/{agentId}/api/…` for this agent ID, or when a path parameter would
 * change the shape of the path. The caller then refuses the request.
 *
 * The agent ID is compared as a value. It is never taken from the URL.
 */
export function agentApiPath(requestUrl: string, agentId: string): string | null {
  if (!isValidAgentId(agentId)) return null;
  let pathname: string;
  try {
    pathname = new URL(requestUrl, 'http://relay.invalid').pathname;
  } catch {
    return null;
  }
  const segments = pathname.split('/');
  // A valid agent ID has no character that a URL escapes, so the segment must
  // be the ID itself.
  if (
    segments.length < 4 ||
    segments[0] !== '' ||
    segments[1] !== 'proxy' ||
    segments[2] !== agentId ||
    segments[3] !== 'api'
  ) {
    return null;
  }
  const decoded: string[] = [];
  for (const segment of segments.slice(3)) {
    let value: string;
    try {
      value = decodeURIComponent(segment);
    } catch {
      return null;
    }
    if (
      value === '' ||
      value === '.' ||
      value === '..' ||
      FORBIDDEN_IN_A_PATH_SEGMENT.test(value)
    ) {
      return null;
    }
    // `…/sessions/{session_id}`: the session ID rules, which are stricter.
    if (decoded.at(-1) === 'sessions' && !isValidSessionId(value)) return null;
    decoded.push(value);
  }
  return `/${decoded.join('/')}`;
}
