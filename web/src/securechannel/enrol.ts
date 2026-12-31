/**
 * Enrol this device with an agent (PROTOCOL.md "Secure channel pairing code
 * version 2" and "Secure channel client rules").
 *
 * The device opens one `requests` connection with the agent key of the code
 * and sends the one-time pairing secret in the open request. Only the open
 * result `ok` pins the key. Until this connection is complete, no other
 * connection to that agent opens.
 */
import { ensureAgentToken } from '../auth/agentTokens';
import { WS_CLOSE } from '../protocol/closeCodes';
import { isValidAgentId } from '../protocol/ids';
import { buildSecureWebSocketUrl } from '../protocol/relayUrls';
import { onPageHide, type PageSignal } from '../realtime/pageLifecycle';
import {
  armConnectDeadline,
  realScheduler,
  type Scheduler,
  type WebSocketLike,
} from '../realtime/webSocketChannel';
import { keyFingerprint, keyFromHex } from './keyFingerprint';
import type { Bytes, X25519KeyPair } from './noiseIk';
import { accountDeviceKey, holdAgentConnections, pinEnrolledAgent } from './runtime';
import { Purpose } from './secureChannel';
import { wrapSecureSocket } from './secureConnect';
import { PURPOSE_NAME } from './secureSocket';

export type EnrolFailure =
  /** This browser has no X25519 in Web Crypto. */
  | 'browserUnsupported'
  | 'keysUnreadable'
  | 'signedOut'
  /** The agent ID of the code or of the claim is not one that an agent can have. */
  | 'invalidAgent'
  /** The relay gave no token for this agent. */
  | 'noToken'
  /** The secret is wrong, used or expired. */
  | 'pairingRefused'
  /** The agent did not prove the key of the code. */
  | 'handshakeFailed'
  | 'agentOffline'
  /** The agent's tunnel does not speak proto-v8. */
  | 'agentTooOld'
  /** The open result `browsers_refused`: a new code does not help. */
  | 'browsersRefused'
  | 'refused'
  | 'unreachable';

export type EnrolResult =
  | { kind: 'enrolled'; fingerprint: string }
  /** A different key was pinned and the user kept it. */
  | { kind: 'cancelled' }
  | { kind: 'failed'; reason: EnrolFailure };

export interface EnrolRequest {
  agentId: string;
  /** The agent public key of the code, 64 lowercase hex characters. */
  agentKey: string;
  /** The one-time secret of the code. It stays in memory and in no log. */
  pairingSecret: string;
  /**
   * A different key is pinned for this agent, by this account or by another
   * account of this device. The answer decides whether the device goes on; it
   * is asked before the connection opens.
   */
  confirmReplace: (pinnedFingerprint: string, newFingerprint: string) => Promise<boolean>;
  socketFactory?: (url: string) => WebSocketLike;
  scheduler?: Scheduler;
  pageHide?: PageSignal;
}

type ConnectionEnd =
  | { kind: 'opened'; close: () => void }
  | { kind: 'failed'; reason: EnrolFailure };

function sameBytes(a: Uint8Array, b: Uint8Array): boolean {
  return a.length === b.length && a.every((byte, index) => byte === b[index]);
}

export async function enrolDevice(request: EnrolRequest): Promise<EnrolResult> {
  if (!isValidAgentId(request.agentId)) return { kind: 'failed', reason: 'invalidAgent' };
  return enrol(request);
}

async function enrol(request: EnrolRequest): Promise<EnrolResult> {
  const { agentId } = request;
  const agentKey = keyFromHex(request.agentKey);
  if (agentKey === null) return { kind: 'failed', reason: 'handshakeFailed' };
  // Read only: sign-in and startup make the device key. An enrolment that finds
  // none fails, so it cannot bring back a key that an account deletion took.
  const keys = await accountDeviceKey();
  if (keys.kind === 'unavailable') return { kind: 'failed', reason: keys.reason };
  const { userId, deviceKey, store } = keys;

  let own: Bytes | null = null;
  let saved: Bytes | null = null;
  try {
    // A device keeps one key for an agent ID. A different key under any
    // account of this device needs the user's answer first.
    for (const pin of await store.pinsForAgent(agentId)) {
      if (pin.userId === userId) own = pin.key;
      if (!sameBytes(pin.key, agentKey) && (saved === null || pin.userId === userId)) {
        saved = pin.key;
      }
    }
  } catch {
    return { kind: 'failed', reason: 'keysUnreadable' };
  }
  const replace = own !== null && !sameBytes(own, agentKey);
  const fingerprint = await keyFingerprint(agentKey);
  if (saved !== null) {
    const confirmed = await request.confirmReplace(await keyFingerprint(saved), fingerprint);
    if (!confirmed) return { kind: 'cancelled' };
  }

  // Held from here, after the user's answer: no other connection to this
  // agent opens while the enrolment connects and pins.
  const release = holdAgentConnections(agentId);
  try {
    return await connectAndPin(request, { userId, deviceKey, agentKey, replace, fingerprint });
  } finally {
    release();
  }
}

async function connectAndPin(
  request: EnrolRequest,
  known: {
    userId: string;
    deviceKey: X25519KeyPair;
    agentKey: Bytes;
    replace: boolean;
    fingerprint: string;
  },
): Promise<EnrolResult> {
  const { agentId } = request;
  const { userId, deviceKey, agentKey, replace, fingerprint } = known;
  const token = await ensureAgentToken(agentId);
  if (token === null) return { kind: 'failed', reason: 'noToken' };

  const end = await new Promise<ConnectionEnd>((resolve) => {
    let handshakeFailed = false;
    let refusal: string | null = null;
    let transportOpened = false;
    let cancelConnectDeadline: (() => void) | null = null;
    const clearConnectDeadline = (): void => {
      cancelConnectDeadline?.();
      cancelConnectDeadline = null;
    };
    const factory =
      request.socketFactory ?? ((url: string) => new WebSocket(url) as unknown as WebSocketLike);
    let socket: WebSocketLike;
    try {
      const raw = factory(
        buildSecureWebSocketUrl({
          base: window.location.origin,
          agentId,
          purpose: PURPOSE_NAME[Purpose.requests],
          token,
        }),
      );
      socket = wrapSecureSocket({
        raw,
        agentId,
        purpose: Purpose.requests,
        deviceKey,
        agentKey,
        pairingSecret: request.pairingSecret,
        // This connection proves the key of the code, not a pinned key, so
        // its outcome is no fact about a pin.
        onOutcome: (outcome) => {
          if (outcome.kind === 'handshakeFailed') handshakeFailed = true;
          if (outcome.kind === 'refused') refusal = outcome.error;
        },
        onTransportOpen: () => {
          transportOpened = true;
          // The handshake after this has its own timers.
          clearConnectDeadline();
        },
      });
    } catch {
      resolve({ kind: 'failed', reason: 'unreachable' });
      return;
    }
    // Without this a stalled TLS handshake or upgrade keeps the pairing
    // screen waiting until the browser gives up, which is 240 s in Chrome.
    cancelConnectDeadline = armConnectDeadline(
      request.scheduler ?? realScheduler,
      request.pageHide ?? onPageHide,
      () => {
        cancelConnectDeadline = null;
        socket.onopen = null;
        socket.onclose = null;
        try {
          socket.close();
        } catch {
          // Already closing or closed.
        }
        resolve({ kind: 'failed', reason: 'unreachable' });
      },
    );
    socket.onopen = () => {
      clearConnectDeadline();
      socket.onclose = null;
      resolve({
        kind: 'opened',
        close: () => {
          socket.close();
        },
      });
    };
    socket.onclose = (event) => {
      clearConnectDeadline();
      let reason: EnrolFailure = 'unreachable';
      if (refusal === 'pairing_refused') reason = 'pairingRefused';
      else if (refusal === 'browsers_refused') reason = 'browsersRefused';
      else if (refusal !== null) reason = 'refused';
      else if (handshakeFailed) reason = 'handshakeFailed';
      else if (event.code === WS_CLOSE.agentTransientOffline) reason = 'agentOffline';
      else if (event.code === WS_CLOSE.secureChannelUnavailable) reason = 'agentTooOld';
      else if (transportOpened) reason = 'agentOffline';
      resolve({ kind: 'failed', reason });
    };
  });
  if (end.kind === 'failed') return end;

  // Complete: the open result was `ok`. Only now the key is pinned, and only
  // while the account still holds the device key that made this connection.
  const pinned = await pinEnrolledAgent(userId, agentId, agentKey, deviceKey, replace);
  end.close();
  if (pinned === 'signedOut') return { kind: 'failed', reason: 'signedOut' };
  if (pinned === 'failed') return { kind: 'failed', reason: 'keysUnreadable' };
  return { kind: 'enrolled', fingerprint };
}
