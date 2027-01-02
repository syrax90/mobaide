/**
 * Where an agent connection goes: the secure route for an agent with a pinned
 * key, and nowhere without one or when the keys cannot be used. Every realtime
 * channel asks here. There is no other route to an agent.
 */
import { ensureAgentToken } from '../auth/agentTokens';
import { DEVICE_PLATFORM, getDeviceId, getDeviceName } from '../auth/deviceIdentity';
import { isValidAgentId, isValidSessionId } from '../protocol/ids';
import { buildSecureWebSocketUrl } from '../protocol/relayUrls';
import type { ChannelTarget, Scheduler, WebSocketLike } from '../realtime/webSocketChannel';
import type { Bytes, X25519KeyPair } from './noiseIk';
import {
  carryApprovalTicketFirst,
  isSecureChannelInstalled,
  noteSecureOutcome,
  resolveAgentSecurity,
} from './runtime';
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

/**
 * The target of one connect attempt of a realtime channel. `null` when the
 * channel cannot connect now: this device is not enrolled with the agent, its
 * keys cannot be used, there is no token, or an ID is not valid.
 *
 * The agent ID, the purpose and the session ID come in as values. The URL is
 * built from them here, and nothing reads them back out of it.
 */
export async function agentChannelTarget(
  base: string,
  spec: AgentChannelSpec,
): Promise<string | ChannelTarget | null> {
  if (!isValidAgentId(spec.agentId)) return null;
  const forSession = spec.purpose === Purpose.sessionIo;
  if (forSession ? !isValidSessionId(spec.sessionId) : spec.sessionId !== undefined) return null;
  const secureUrl = (token: string): string =>
    buildSecureWebSocketUrl({
      base,
      agentId: spec.agentId,
      purpose: PURPOSE_NAME[spec.purpose],
      ...(spec.sessionId === undefined ? {} : { sessionId: spec.sessionId }),
      token,
    });
  // A unit test of another layer runs with no secure channel: its fake socket
  // gets the bare URL. The app has no such branch.
  if (import.meta.env.MODE === 'test' && !isSecureChannelInstalled()) {
    const token = await ensureAgentToken(spec.agentId).catch(() => null);
    return token === null ? null : secureUrl(token);
  }
  let security = await resolveAgentSecurity(spec.agentId);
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
  const { deviceKey, agentKey } = security;
  return {
    url: secureUrl(token),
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
