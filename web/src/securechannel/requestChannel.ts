/**
 * The request channel of one agent (PROTOCOL.md "Secure channel request
 * channel"): every agent API call of a device with a pinned key travels here
 * and no longer on the HTTP proxy route. The caller sees the same status codes
 * and bodies as on that route.
 *
 * One connection serves the agent. It opens when a request needs it and closes
 * after a quiet time. The socket, the clock, the timers and the request IDs
 * are injected.
 */
import { onPageHide, type PageSignal } from '../realtime/pageLifecycle';
import { armConnectDeadline, realScheduler, type Scheduler } from '../realtime/webSocketChannel';
import { elapsedNow } from './clock';
import {
  APPROVAL_REFUSED_DETAIL,
  BROWSERS_REFUSED_DETAIL,
  DEVICE_REMOVED_DETAIL,
  KEY_NOT_PROVED_DETAIL,
} from './refusals';
import type { SecureSocketOutcome } from './secureSocket';

export const REQUEST_TIMEOUT_MS = 30_000;
const IDLE_CLOSE_MS = 60_000;
/** A refusal is not asked again for this long: each ask costs a connection. */
const REFUSAL_HOLD_MS = 30_000;
/**
 * After failed handshakes in a row, the key of the computer changed: the hold
 * starts here and doubles after each one, up to `REFUSAL_HOLD_MS`.
 */
const HANDSHAKE_HOLD_FIRST_MS = 1_000;
const MAX_HOLD_DOUBLINGS = 16;

function handshakeHoldMs(failures: number): number {
  const doublings = Math.min(Math.max(failures - 1, 0), MAX_HOLD_DOUBLINGS);
  return Math.min(REFUSAL_HOLD_MS, HANDSHAKE_HOLD_FIRST_MS * 2 ** doublings);
}

const REQUEST_ID_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;
const REQUEST_METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);

export const AGENT_OFFLINE_DETAIL = 'Agent is offline';
export const AGENT_TIMEOUT_DETAIL = 'Agent did not respond in time';
export { DEVICE_REMOVED_DETAIL };

export interface AgentRequest {
  method: string;
  /** The agent API path, for example `/api/sessions`. */
  path: string;
  query?: Record<string, string>;
  body?: unknown;
  /**
   * A caller that sends the same call again after a `503` can pass the same ID.
   * `409` `duplicate_request` then says that the call ran and its response was
   * lost: read the state again.
   */
  requestId?: string;
  signal?: AbortSignal;
}

export interface AgentResponse {
  status: number;
  body?: unknown;
}

/** The request could not leave this device: the relay was not reached. */
export class RequestChannelUnreachableError extends TypeError {
  constructor() {
    super('Failed to reach the relay');
    this.name = 'RequestChannelUnreachableError';
  }
}

/** The slice of a secure socket that the channel uses. */
export interface RequestSocket {
  onopen: (() => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code: number; reason: string }) => void) | null;
  send(data: string): void;
  close(): void;
  /** Close with `4021`: a message was not readable JSON. */
  failRecord(): void;
}

export interface RequestSocketHooks {
  onOutcome: (outcome: SecureSocketOutcome) => void;
  onTransportOpen: () => void;
}

export type RequestSocketResult =
  | { kind: 'socket'; socket: RequestSocket }
  /** No connection can be made now; `detail` is the text of the `503`. */
  | { kind: 'unavailable'; detail: string };

export interface RequestChannelOptions {
  /** Start one `requests` connection. The socket is not open yet. */
  openSocket: (hooks: RequestSocketHooks) => Promise<RequestSocketResult>;
  /** The connection closed before the open result, with this close code. */
  onConnectFailed?: (code: number, reason: string, transportOpened: boolean) => void;
  /** A connection opened: the open result was `ok`. */
  onOpen?: () => void;
  now?: () => number;
  scheduler?: Scheduler;
  pageHide?: PageSignal;
  /** At least 128 random bits from `[A-Za-z0-9._:-]`, at most 64 characters. */
  newRequestId?: () => string;
}

export function randomRequestId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

// The answers that came from the agent, inside the secure channel. Every other
// response (a timeout, a closed connection, a refusal, a duplicate that this
// channel caught itself) is one that the client made.
const agentAnswers = new WeakSet<AgentResponse>();

/**
 * Whether the agent itself sent this answer in the secure channel. PROTOCOL.md
 * "Secure channel order queue": only such an answer can end a queued order.
 */
export function isAgentAnswer(response: AgentResponse): boolean {
  return agentAnswers.has(response);
}

export function isDuplicateRequest(response: AgentResponse): boolean {
  const { body } = response;
  return (
    response.status === 409 &&
    typeof body === 'object' &&
    body !== null &&
    (body as { detail?: unknown }).detail === 'duplicate_request'
  );
}

type Connected =
  | { kind: 'open'; socket: RequestSocket }
  | { kind: 'unreachable' }
  | { kind: 'closed'; detail: string };

type Exchange =
  | { kind: 'response'; response: AgentResponse }
  | { kind: 'timeout' }
  | { kind: 'aborted' }
  | { kind: 'unreachable' }
  /** `sent`: the connection closed after the request went out on it. */
  | { kind: 'closed'; detail: string; sent: boolean };

interface Waiting {
  settle: (exchange: Exchange) => void;
}

function abortError(): DOMException {
  return new DOMException('The request was aborted.', 'AbortError');
}

function detail(text: string): { detail: string } {
  return { detail: text };
}

export class AgentRequestChannel {
  private readonly options: RequestChannelOptions;
  private readonly now: () => number;
  private readonly scheduler: Scheduler;
  private readonly pageHide: PageSignal;
  private readonly newRequestId: () => string;
  private socket: RequestSocket | null = null;
  private connecting: Promise<Connected> | null = null;
  private readonly waiting = new Map<string, Waiting>();
  private cancelIdleClose: (() => void) | null = null;
  private refusal: { detail: string; until: number } | null = null;
  /** Failed handshakes in a row, until a connection opens. */
  private handshakeFailures = 0;
  private closed = false;
  // Moves at each reset: a connection that was still opening then is not used.
  private epoch = 0;

  constructor(options: RequestChannelOptions) {
    this.options = options;
    this.now = options.now ?? elapsedNow;
    this.scheduler = options.scheduler ?? realScheduler;
    this.pageHide = options.pageHide ?? onPageHide;
    this.newRequestId = options.newRequestId ?? randomRequestId;
  }

  /**
   * Run one agent API call. Resolves with the agent's status and body, with
   * `504` after 30 seconds, or with `503` when the connection closed. Rejects
   * with `RequestChannelUnreachableError` when the relay was not reached, and
   * with an `AbortError` when the caller aborted.
   */
  async request(request: AgentRequest): Promise<AgentResponse> {
    const method = request.method.toUpperCase();
    if (!REQUEST_METHODS.has(method)) {
      return { status: 405, body: detail('Method Not Allowed') };
    }
    if (request.requestId !== undefined && !REQUEST_ID_PATTERN.test(request.requestId)) {
      throw new RangeError('requestId must have 1 to 64 characters of [A-Za-z0-9._:-]');
    }
    const deadline = this.now() + REQUEST_TIMEOUT_MS;
    // A GET changes nothing, so the channel sends it again by itself one time
    // when the connection closed under it. It uses the same ID: if the agent
    // answers "duplicate", the first run happened, and reading the state again
    // is one more GET with a new ID.
    const idempotent = method === 'GET' && request.requestId === undefined;
    let requestId = request.requestId ?? this.newRequestId();
    let resent = false;
    let reread = false;
    for (;;) {
      const exchange = await this.exchange(requestId, method, request, deadline);
      switch (exchange.kind) {
        case 'response':
          if (resent && !reread && isDuplicateRequest(exchange.response)) {
            reread = true;
            requestId = this.newRequestId();
            continue;
          }
          return exchange.response;
        case 'timeout':
          return { status: 504, body: detail(AGENT_TIMEOUT_DETAIL) };
        case 'aborted':
          throw abortError();
        case 'unreachable':
          throw new RequestChannelUnreachableError();
        case 'closed':
          if (idempotent && exchange.sent && !resent) {
            resent = true;
            continue;
          }
          return { status: 503, body: detail(exchange.detail) };
      }
    }
  }

  /**
   * Open the connection with no request, for what its open request carries
   * (an approval ticket). Resolves when the attempt ended, with whether the
   * connection is open, or with `false` after 30 seconds: the attempt then
   * goes on for the next caller. A connection that nothing uses closes after
   * the quiet time.
   */
  open(): Promise<boolean> {
    return new Promise<boolean>((resolve) => {
      const cancelTimeout = this.scheduler.schedule(() => {
        resolve(false);
      }, REQUEST_TIMEOUT_MS);
      void this.connect().then((connected) => {
        cancelTimeout();
        resolve(connected.kind === 'open');
      });
    });
  }

  /** Close the connection. Each open request gets `503`. The channel can be used again. */
  reset(): void {
    this.refusal = null;
    this.handshakeFailures = 0;
    this.dropSocket(AGENT_OFFLINE_DETAIL);
  }

  /** Close for good, for an account or an agent that is gone. */
  dispose(): void {
    this.closed = true;
    this.reset();
  }

  private exchange(
    requestId: string,
    method: string,
    request: AgentRequest,
    deadline: number,
  ): Promise<Exchange> {
    return new Promise<Exchange>((resolve) => {
      const { signal } = request;
      let done = false;
      let sent = false;
      const onAbort = (): void => {
        settle({ kind: 'aborted' });
      };
      const settle = (exchange: Exchange): void => {
        if (done) return;
        done = true;
        cancelTimeout();
        signal?.removeEventListener('abort', onAbort);
        if (this.waiting.get(requestId) === entry) this.waiting.delete(requestId);
        this.closeWhenIdle();
        resolve(exchange);
      };
      const entry: Waiting = {
        settle: (exchange) => {
          settle(exchange.kind === 'closed' ? { ...exchange, sent } : exchange);
        },
      };
      const cancelTimeout = this.scheduler.schedule(
        () => {
          settle({ kind: 'timeout' });
        },
        Math.max(0, deadline - this.now()),
      );
      if (signal?.aborted === true) {
        settle({ kind: 'aborted' });
        return;
      }
      signal?.addEventListener('abort', onAbort);
      if (this.waiting.has(requestId)) {
        // The agent would refuse the second one anyway.
        settle({ kind: 'response', response: { status: 409, body: detail('duplicate_request') } });
        return;
      }
      this.waiting.set(requestId, entry);
      this.cancelIdleClose?.();
      this.cancelIdleClose = null;

      void this.connect().then((connected) => {
        if (done) return;
        if (connected.kind === 'unreachable') {
          settle({ kind: 'unreachable' });
          return;
        }
        if (connected.kind === 'closed') {
          settle({ kind: 'closed', detail: connected.detail, sent: false });
          return;
        }
        const message: Record<string, unknown> = {
          request_id: requestId,
          method,
          path: request.path,
        };
        if (request.query !== undefined && Object.keys(request.query).length > 0) {
          message.query = request.query;
        }
        if (request.body !== undefined) message.body = request.body;
        sent = true;
        connected.socket.send(JSON.stringify(message));
      });
    });
  }

  private connect(): Promise<Connected> {
    if (this.closed) return Promise.resolve({ kind: 'closed', detail: AGENT_OFFLINE_DETAIL });
    if (this.socket !== null) return Promise.resolve({ kind: 'open', socket: this.socket });
    const refusal = this.refusal;
    if (refusal !== null) {
      if (this.now() < refusal.until) {
        return Promise.resolve({ kind: 'closed', detail: refusal.detail });
      }
      this.refusal = null;
    }
    this.connecting ??= this.openConnection().finally(() => {
      this.connecting = null;
    });
    return this.connecting;
  }

  private async openConnection(): Promise<Connected> {
    const epoch = this.epoch;
    let transportOpened = false;
    let refused: string | null = null;
    let handshakeFailed = false;
    let cancelConnectDeadline: (() => void) | null = null;
    const clearConnectDeadline = (): void => {
      cancelConnectDeadline?.();
      cancelConnectDeadline = null;
    };
    let result: RequestSocketResult;
    try {
      result = await this.options.openSocket({
        onOutcome: (outcome) => {
          if (outcome.kind === 'refused') refused = outcome.error;
          if (outcome.kind === 'handshakeFailed') handshakeFailed = true;
        },
        onTransportOpen: () => {
          transportOpened = true;
          // The handshake after this has its own timers.
          clearConnectDeadline();
        },
      });
    } catch {
      return { kind: 'unreachable' };
    }
    if (result.kind === 'unavailable') return { kind: 'closed', detail: result.detail };
    const { socket } = result;
    if (this.closed || epoch !== this.epoch) {
      socket.close();
      return { kind: 'closed', detail: AGENT_OFFLINE_DETAIL };
    }
    return new Promise<Connected>((resolve) => {
      // A stalled TLS handshake or upgrade would hold every call of this
      // agent until the browser gives up, which is 240 s in Chrome.
      if (!transportOpened) {
        cancelConnectDeadline = armConnectDeadline(this.scheduler, this.pageHide, () => {
          cancelConnectDeadline = null;
          socket.onopen = null;
          socket.onclose = null;
          try {
            socket.close();
          } catch {
            // Already closing or closed.
          }
          this.options.onConnectFailed?.(1006, '', false);
          resolve({ kind: 'unreachable' });
        });
      }
      socket.onopen = () => {
        clearConnectDeadline();
        if (this.closed || epoch !== this.epoch) {
          socket.onclose = null;
          socket.close();
          resolve({ kind: 'closed', detail: AGENT_OFFLINE_DETAIL });
          return;
        }
        this.socket = socket;
        this.handshakeFailures = 0;
        socket.onmessage = (event) => {
          this.readResponse(socket, event.data);
        };
        socket.onclose = () => {
          if (this.socket !== socket) return;
          this.socket = null;
          this.failWaiting(AGENT_OFFLINE_DETAIL);
        };
        resolve({ kind: 'open', socket });
        this.closeWhenIdle();
        this.options.onOpen?.();
      };
      socket.onclose = (event) => {
        clearConnectDeadline();
        this.options.onConnectFailed?.(event.code, event.reason, transportOpened);
        if (refused === 'device_not_enrolled') {
          // A fact from inside the channel. The pin stays, and no request
          // goes out in plaintext.
          this.refusal = { detail: DEVICE_REMOVED_DETAIL, until: this.now() + REFUSAL_HOLD_MS };
          resolve({ kind: 'closed', detail: DEVICE_REMOVED_DETAIL });
          return;
        }
        if (refused === 'browsers_refused') {
          // The same kind of fact: the pin stays and nothing goes out in plaintext.
          this.refusal = { detail: BROWSERS_REFUSED_DETAIL, until: this.now() + REFUSAL_HOLD_MS };
          resolve({ kind: 'closed', detail: BROWSERS_REFUSED_DETAIL });
          return;
        }
        if (refused === 'approval_refused') {
          // The ticket of this device is gone now, so the next open request
          // has none, and its answer starts the hold above.
          resolve({ kind: 'closed', detail: APPROVAL_REFUSED_DETAIL });
          return;
        }
        if (handshakeFailed) {
          // The agent answered, so it is not offline. It did not prove the
          // pinned key, and the state of the computer says so when it lasts.
          this.handshakeFailures += 1;
          this.refusal = {
            detail: KEY_NOT_PROVED_DETAIL,
            until: this.now() + handshakeHoldMs(this.handshakeFailures),
          };
          resolve({ kind: 'closed', detail: KEY_NOT_PROVED_DETAIL });
          return;
        }
        resolve(
          transportOpened
            ? { kind: 'closed', detail: AGENT_OFFLINE_DETAIL }
            : { kind: 'unreachable' },
        );
      };
    });
  }

  private readResponse(socket: RequestSocket, data: unknown): void {
    let response: unknown;
    try {
      response = typeof data === 'string' ? JSON.parse(data) : null;
    } catch {
      response = null;
    }
    if (typeof response !== 'object' || response === null || Array.isArray(response)) {
      socket.failRecord();
      return;
    }
    const { request_id: requestId, status, body } = response as {
      request_id?: unknown;
      status?: unknown;
      body?: unknown;
    };
    if (typeof requestId !== 'string' || typeof status !== 'number') return;
    const entry = this.waiting.get(requestId);
    if (entry === undefined) return;
    const answer: AgentResponse = body === undefined ? { status } : { status, body };
    agentAnswers.add(answer);
    entry.settle({ kind: 'response', response: answer });
  }

  private failWaiting(text: string): void {
    for (const entry of [...this.waiting.values()]) {
      entry.settle({ kind: 'closed', detail: text, sent: false });
    }
  }

  private dropSocket(text: string): void {
    this.epoch += 1;
    this.cancelIdleClose?.();
    this.cancelIdleClose = null;
    const socket = this.socket;
    this.socket = null;
    if (socket !== null) {
      socket.onopen = null;
      socket.onmessage = null;
      socket.onclose = null;
      socket.close();
    }
    this.failWaiting(text);
  }

  private closeWhenIdle(): void {
    if (this.waiting.size > 0 || this.socket === null || this.cancelIdleClose !== null) return;
    this.cancelIdleClose = this.scheduler.schedule(() => {
      this.cancelIdleClose = null;
      if (this.waiting.size === 0) this.dropSocket(AGENT_OFFLINE_DETAIL);
    }, IDLE_CLOSE_MS);
  }
}
