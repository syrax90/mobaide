/**
 * Where an agent connection goes: the plaintext proto-v7 route for an agent
 * with no pinned key, the secure route for an agent with one, and nowhere when
 * the keys cannot be used. Every realtime channel and the request channel ask
 * here, so no other code chooses between the two routes.
 */
import { ensureAgentToken } from '../auth/agentTokens';
import { DEVICE_PLATFORM, getDeviceId, getDeviceName } from '../auth/deviceIdentity';
import { isValidAgentId, isValidSessionId } from '../protocol/ids';
import { buildSecureWebSocketUrl, buildWebSocketUrl } from '../protocol/relayUrls';
import type { ChannelTarget, Scheduler, WebSocketLike } from '../realtime/webSocketChannel';
import type { Bytes, X25519KeyPair } from './noiseIk';
import { carryApprovalTicketFirst, noteSecureOutcome, resolveAgentSecurity } from './runtime';
import { strictHintHolds, waitForPlaintextTurn, waitForStrictHints } from './strictMode';
import { Purpose, cleanDeviceName } from './secureChannel';
import {
  PURPOSE_NAME,
  SecureSocket,
  type SecureSocketOutcome,
} from './secureSocket';

export interface SecureSocketRequest {
  raw: WebSocketLike;
  agentId: string;
  purpose: Purpose;
  sessionId?: string;
  deviceKey: X25519KeyPair;
  agentKey: Bytes;
  /** Only for the enrolment connection. */
  pairingSecret?: string;
  /** Only for a `requests` connection to an agent that this device holds a ticket for. */
  approvalTicket?: string;
  /** Text messages that the consumer parses itself. */
  validateJson?: boolean;
  onOutcome: (outcome: SecureSocketOutcome) => void;
  onTransportOpen?: () => void;
  now?: () => number;
  scheduler?: Scheduler;
}

/** Put a secure socket around a raw one. Closes the raw socket if it cannot. */
export function wrapSecureSocket(request: SecureSocketRequest): SecureSocket {
  try {
    if (request.pairingSecret !== undefined && request.approvalTicket !== undefined) {
      throw new RangeError('an open request never has a pairing secret and an approval ticket');
    }
    return new SecureSocket({
      raw: request.raw,
      purpose: request.purpose,
      agentId: request.agentId,
      ...(request.sessionId === undefined ? {} : { sessionId: request.sessionId }),
      deviceKey: request.deviceKey,
      agentPublicKey: request.agentKey,
      hello: { name: cleanDeviceName(getDeviceName()), platform: DEVICE_PLATFORM },
      openRequest: {
        device_id: getDeviceId(),
        ...(request.pairingSecret === undefined ? {} : { pairing_secret: request.pairingSecret }),
        ...(request.approvalTicket === undefined ? {} : { approval_ticket: request.approvalTicket }),
      },
      messages: request.purpose === Purpose.sessionIo ? 'binary' : 'text',
      ...(request.validateJson === undefined ? {} : { validateJson: request.validateJson }),
      onOutcome: request.onOutcome,
      ...(request.onTransportOpen === undefined
        ? {}
        : { onTransportOpen: request.onTransportOpen }),
      ...(request.now === undefined ? {} : { now: request.now }),
      ...(request.scheduler === undefined ? {} : { scheduler: request.scheduler }),
    });
  } catch (error) {
    try {
      request.raw.close();
    } catch {
      // The raw socket never opened.
    }
    throw error;
  }
}

export interface AgentChannelSpec {
  agentId: string;
  purpose: Exclude<Purpose, typeof Purpose.requests>;
  /** For `session_io` only, not encoded. */
  sessionId?: string;
}

/** The agent-relative path of the plaintext route of each purpose. */
function plaintextPath(spec: AgentChannelSpec): string {
  switch (spec.purpose) {
    case Purpose.sessionIo:
      return `ws/session/${encodeURIComponent(spec.sessionId ?? '')}`;
    case Purpose.sessionsList:
      return 'ws/sessions';
    case Purpose.events:
      return 'ws/events';
    case Purpose.autoscan:
      return 'ws/autoscan';
  }
}

/**
 * The target of one connect attempt of a realtime channel. `null` when the
 * channel cannot connect now: no token, the keys of this device cannot be
 * used, or an ID is not valid. A pinned agent never gets the plaintext route.
 *
 * The agent ID, the purpose and the session ID come in as values. Both routes
 * are built from them here, and nothing reads them back out of a URL.
 */
export async function agentChannelTarget(
  base: string,
  spec: AgentChannelSpec,
): Promise<string | ChannelTarget | null> {
  if (!isValidAgentId(spec.agentId)) return null;
  const forSession = spec.purpose === Purpose.sessionIo;
  if (forSession ? !isValidSessionId(spec.sessionId) : spec.sessionId !== undefined) return null;
  let security = await resolveAgentSecurity(spec.agentId);
  // A pin that came during the wait for the agent list takes the secure route.
  if (security.mode === 'plaintext' && (await waitForStrictHints())) {
    security = await resolveAgentSecurity(spec.agentId);
  }
  // The agent list says strict mode: no plaintext try at all while it does.
  if (security.mode === 'plaintext' && strictHintHolds(spec.agentId)) return null;
  // An agent in strict mode refused plaintext: one try in 30 s. A pin that
  // came during the wait takes the secure route instead.
  if (security.mode === 'plaintext' && (await waitForPlaintextTurn(spec.agentId))) {
    security = await resolveAgentSecurity(spec.agentId);
    if (security.mode === 'plaintext' && strictHintHolds(spec.agentId)) return null;
  }
  // Pairing order: while this device holds an approval ticket for the agent,
  // the `requests` connection that carries it completes before this one opens.
  if (security.mode === 'secure' && security.approvalTicket !== undefined) {
    await carryApprovalTicketFirst(spec.agentId);
    security = await resolveAgentSecurity(spec.agentId);
  }
  if (security.mode === 'blocked') return null;
  // A mint that fails on the network rejects. As a null target the channel
  // retries it; a rejection would stop the channel for good on a short outage.
  const token = await ensureAgentToken(spec.agentId).catch(() => null);
  if (token === null) return null;
  if (security.mode === 'plaintext') {
    return buildWebSocketUrl({
      base,
      mode: 'relay',
      path: plaintextPath(spec),
      agentId: spec.agentId,
      token,
    });
  }
  const { deviceKey, agentKey } = security;
  return {
    url: buildSecureWebSocketUrl({
      base,
      agentId: spec.agentId,
      purpose: PURPOSE_NAME[spec.purpose],
      ...(spec.sessionId === undefined ? {} : { sessionId: spec.sessionId }),
      token,
    }),
    wrap: (raw, transportOpened) =>
      wrapSecureSocket({
        raw,
        agentId: spec.agentId,
        purpose: spec.purpose,
        ...(spec.sessionId === undefined ? {} : { sessionId: spec.sessionId }),
        deviceKey,
        agentKey,
        onOutcome: (outcome) => {
          noteSecureOutcome(spec.agentId, outcome);
        },
        onTransportOpen: transportOpened,
      }),
  };
}
