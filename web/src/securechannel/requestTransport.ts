/**
 * The transport of the typed agent API client. For an agent with a pinned key
 * it answers each call from the request channel, as a `Response` with the same
 * status and JSON body as the proxy route gives. For an agent with no pinned
 * key it is the plain `fetch` to that route.
 */
import { clearAgentToken, ensureAgentToken } from '../auth/agentTokens';
import { agentApiPath } from '../protocol/ids';
import { buildSecureWebSocketUrl } from '../protocol/relayUrls';
import { closePolicyFor } from '../realtime/closePolicy';
import type { WebSocketLike } from '../realtime/webSocketChannel';
import { isValidAgentId } from '../protocol/ids';
import {
  AGENT_OFFLINE_DETAIL,
  AgentRequestChannel,
  RequestChannelUnreachableError,
  type AgentRequest,
  type AgentResponse,
  type RequestSocketHooks,
  type RequestSocketResult,
} from './requestChannel';
import {
  noteSecureOutcome,
  onAgentSecurityChange,
  resolveAgentSecurity,
  setApprovalTicketCarrier,
} from './runtime';
import { BLOCKED_DETAIL, STRICT_REQUIRED_DETAIL } from './refusals';
import {
  SECURE_CHANNEL_REQUIRED_DETAIL,
  claimPlaintextTry,
  notePlaintextAnswer,
  noteStrictRefusal,
  strictHintHolds,
  waitForStrictHints,
} from './strictMode';
import { Purpose } from './secureChannel';
import { wrapSecureSocket } from './secureConnect';
import { PURPOSE_NAME } from './secureSocket';

/** The header a caller sets to send a call again with the request ID it used before. */
export const REQUEST_ID_HEADER = 'X-Mobaide-Request-Id';

export { BLOCKED_DETAIL };

/** The request is not exactly a call to this agent's API: nothing is sent. */
export const ROUTE_REFUSED_DETAIL = 'The request is not a valid agent API call.';

/** An order went to an agent that this device has no pinned key for: it never goes out. */
export const NOT_PINNED_DETAIL = 'This computer is not encrypted on this device.';

/** The relay was not reached: the order got no answer. */
export const UNREACHABLE_DETAIL = 'Could not reach the server.';

/** Failures to reach the relay in a row before the agent token is made again. */
const UNREACHABLE_BEFORE_REMINT = 3;

type SocketFactory = (url: string) => WebSocketLike;

let socketFactory: SocketFactory = (url) => new WebSocket(url) as unknown as WebSocketLike;

/** Test seam: the raw WebSocket of the request channels. */
export function setRequestSocketFactory(next: SocketFactory | null): void {
  socketFactory = next ?? ((url) => new WebSocket(url) as unknown as WebSocketLike);
}

const channels = new Map<string, AgentRequestChannel>();
const unreachableCounts = new Map<string, number>();

async function openRequestSocket(
  agentId: string,
  hooks: RequestSocketHooks,
): Promise<RequestSocketResult> {
  const security = await resolveAgentSecurity(agentId);
  if (security.mode === 'blocked') {
    return { kind: 'unavailable', detail: BLOCKED_DETAIL[security.reason] };
  }
  // The pin went away after the call chose this channel. The call fails; the
  // next one takes the proxy route.
  if (security.mode === 'plaintext') return { kind: 'unavailable', detail: AGENT_OFFLINE_DETAIL };
  const token = await ensureAgentToken(agentId);
  if (token === null) return { kind: 'unavailable', detail: AGENT_OFFLINE_DETAIL };
  const raw = socketFactory(
    buildSecureWebSocketUrl({
      base: window.location.origin,
      agentId,
      purpose: PURPOSE_NAME[Purpose.requests],
      token,
    }),
  );
  // While this device holds an approval ticket for the agent, each open
  // request of this connection carries it.
  const { approvalTicket } = security;
  const socket = wrapSecureSocket({
    raw,
    agentId,
    purpose: Purpose.requests,
    deviceKey: security.deviceKey,
    agentKey: security.agentKey,
    ...(approvalTicket === undefined ? {} : { approvalTicket }),
    validateJson: false,
    onOutcome: (outcome) => {
      noteSecureOutcome(agentId, outcome, approvalTicket);
      hooks.onOutcome(outcome);
    },
    onTransportOpen: () => {
      unreachableCounts.delete(agentId);
      hooks.onTransportOpen();
    },
  });
  return { kind: 'socket', socket };
}

/**
 * The same credential rules as the realtime channels. A browser sees a token
 * that the relay refused before the upgrade only as a socket that never
 * opened, so a few of those in a row drop the cached token too.
 */
function connectFailed(agentId: string, code: number, reason: string, opened: boolean): void {
  let clear = closePolicyFor(code, 'agent', reason).clearAgentToken;
  if (!opened) {
    const count = (unreachableCounts.get(agentId) ?? 0) + 1;
    unreachableCounts.set(agentId, count);
    if (count >= UNREACHABLE_BEFORE_REMINT) clear = true;
  }
  if (clear) {
    unreachableCounts.delete(agentId);
    clearAgentToken(agentId);
  }
}

const openListeners = new Set<(agentId: string) => void>();

/**
 * Called each time a `requests` connection to an agent opens. The order
 * queue sends what waits for that agent then.
 */
export function onRequestChannelOpen(listener: (agentId: string) => void): () => void {
  openListeners.add(listener);
  return () => {
    openListeners.delete(listener);
  };
}

function requestChannelFor(agentId: string): AgentRequestChannel {
  let channel = channels.get(agentId);
  if (channel === undefined) {
    channel = new AgentRequestChannel({
      openSocket: (hooks) => openRequestSocket(agentId, hooks),
      onConnectFailed: (code, reason, opened) => {
        connectFailed(agentId, code, reason, opened);
      },
      onOpen: () => {
        for (const listener of [...openListeners]) listener(agentId);
      },
    });
    channels.set(agentId, channel);
  }
  return channel;
}

/** Close the request connection of one agent, or of every agent. */
export function resetRequestChannels(agentId: string | null = null): void {
  for (const [id, channel] of [...channels]) {
    if (agentId !== null && id !== agentId) continue;
    channel.dispose();
    channels.delete(id);
  }
}

/**
 * Open the `requests` connection of an agent only for the approval ticket
 * that this device holds for it (PROTOCOL.md "Secure channel approval
 * ticket"). Resolves when the attempt ended; nothing opens without a ticket.
 */
export async function openRequestChannelForTicket(agentId: string): Promise<void> {
  if (!isValidAgentId(agentId)) return;
  const security = await resolveAgentSecurity(agentId);
  if (security.mode !== 'secure' || security.approvalTicket === undefined) return;
  await requestChannelFor(agentId).open();
}

let stopWatching: (() => void) | null = null;

/**
 * A pin that changed, or another account: the open connection used the old
 * keys. Also gives the runtime the connection that carries an approval ticket.
 */
export function watchRequestChannels(): void {
  stopWatching?.();
  stopWatching = onAgentSecurityChange(resetRequestChannels);
  setApprovalTicketCarrier(openRequestChannelForTicket);
}

/**
 * The call as the proxy route would forward it: the decoded agent API path,
 * the query as strings, and a JSON body for every method but GET.
 */
async function toAgentRequest(request: Request, path: string): Promise<AgentRequest> {
  const url = new URL(request.url);
  const method = request.method.toUpperCase();
  const agentRequest: AgentRequest = { method, path, signal: request.signal };
  const query: Record<string, string> = {};
  let hasQuery = false;
  for (const [key, value] of url.searchParams) {
    Object.defineProperty(query, key, { value, enumerable: true, writable: true, configurable: true });
    hasQuery = true;
  }
  if (hasQuery) agentRequest.query = query;
  if (method !== 'GET') {
    const text = await request.text();
    if (text !== '') {
      try {
        agentRequest.body = JSON.parse(text) as unknown;
      } catch {
        // The proxy route forwards no body when it is not JSON.
      }
    }
  }
  const requestId = request.headers.get(REQUEST_ID_HEADER);
  if (requestId !== null && /^[A-Za-z0-9._:-]{1,64}$/.test(requestId)) {
    agentRequest.requestId = requestId;
  }
  return agentRequest;
}

function jsonResponse(status: number, body: unknown): Response {
  const valid = Number.isInteger(status) && status >= 200 && status <= 599 ? status : 502;
  if (valid === 204 || valid === 205 || valid === 304) return new Response(null, { status: valid });
  return new Response(JSON.stringify(body ?? null), {
    status: valid,
    headers: { 'Content-Type': 'application/json' },
  });
}

async function isSecureChannelRequired(response: Response): Promise<boolean> {
  try {
    const body: unknown = await response.clone().json();
    return (
      typeof body === 'object' &&
      body !== null &&
      (body as { detail?: unknown }).detail === SECURE_CHANNEL_REQUIRED_DETAIL
    );
  } catch {
    return false;
  }
}

/**
 * The proxy route, for an agent with no pinned key. An agent in strict mode
 * gets one try in 30 s; the calls between get the same `403` from this client.
 * All carry the user text: the relay's code is read here, before the body is
 * replaced.
 */
async function plaintextCall(agentId: string, request: Request): Promise<Response> {
  if (claimPlaintextTry(agentId) > 0) {
    return jsonResponse(403, { detail: STRICT_REQUIRED_DETAIL });
  }
  const response = await globalThis.fetch(request);
  if (response.status === 403) {
    if (await isSecureChannelRequired(response)) {
      noteStrictRefusal(agentId);
      return jsonResponse(403, { detail: STRICT_REQUIRED_DETAIL });
    }
  } else if (response.ok) {
    notePlaintextAnswer(agentId);
  }
  return response;
}

/**
 * The agent ID is a value from the caller. The URL is only checked against
 * it: a request that is not exactly `/proxy/{agentId}/api/…` is refused here
 * with `503`, before the choice between the two routes, so it can never
 * reach the plaintext route by a path that this code did not understand.
 */
export async function secureAgentTransport(agentId: string, request: Request): Promise<Response> {
  const path = agentApiPath(request.url, agentId);
  if (path === null) return jsonResponse(503, { detail: ROUTE_REFUSED_DETAIL });
  let security = await resolveAgentSecurity(agentId);
  // A pin that came during the wait for the agent list takes the secure route.
  if (security.mode === 'plaintext' && (await waitForStrictHints())) {
    security = await resolveAgentSecurity(agentId);
  }
  if (security.mode === 'plaintext') {
    // While the agent list says strict mode, no call goes out.
    if (strictHintHolds(agentId)) return jsonResponse(403, { detail: STRICT_REQUIRED_DETAIL });
    return plaintextCall(agentId, request);
  }
  if (security.mode === 'blocked') {
    return jsonResponse(503, { detail: BLOCKED_DETAIL[security.reason] });
  }
  const response = await requestChannelFor(agentId).request(await toAgentRequest(request, path));
  return jsonResponse(response.status, response.body);
}

/**
 * A call that exists only on the request channel: the device list and the
 * orders of PROTOCOL.md "Secure channel device management". It never takes
 * the proxy route. An agent with no pinned key, or keys that cannot be used,
 * get nothing, and the answer is a `503` with the reason. A relay that was not
 * reached is a `503` too: the order got no answer.
 */
export async function sendAgentRequest(
  agentId: string,
  request: AgentRequest,
): Promise<AgentResponse> {
  if (!isValidAgentId(agentId)) {
    return { status: 503, body: { detail: BLOCKED_DETAIL.invalidAgent } };
  }
  const security = await resolveAgentSecurity(agentId);
  if (security.mode === 'blocked') {
    return { status: 503, body: { detail: BLOCKED_DETAIL[security.reason] } };
  }
  if (security.mode === 'plaintext') return { status: 503, body: { detail: NOT_PINNED_DETAIL } };
  try {
    return await requestChannelFor(agentId).request(request);
  } catch (error) {
    if (error instanceof RequestChannelUnreachableError) {
      return { status: 503, body: { detail: UNREACHABLE_DETAIL } };
    }
    throw error;
  }
}
