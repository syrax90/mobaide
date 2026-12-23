import { DEVICE_PLATFORM, getDeviceId, getDeviceName } from '../auth/deviceIdentity';
import { isValidAgentId } from '../protocol/ids';
import type { components } from './generated/central-server';
import { relayClient } from './clients';
import { toApiError } from './errors';

export interface Agent {
  agentId: string;
  name: string;
  online: boolean;
  createdAt: string;
  lastSeenAt: string | null;
  agentVersion: string | null;
  agentProtocolVersion: number | null;
  /**
   * The build that last connected takes add and remove orders (PROTOCOL.md
   * "Secure channel device management", Capability). `false`: send and queue none.
   */
  supportsDeviceOrders: boolean;
  /**
   * The relay stored that the agent is in strict mode (PROTOCOL.md "Secure
   * channel strict mode", The list hint). Only a hint that previews are off:
   * it never selects a route.
   */
  strictMode: boolean;
}

type AgentSummary = components['schemas']['AgentSummary'];

/**
 * Online agents first, each part in the account's order (the user's own,
 * set from the sessions panel; the server answers in it). A stable sort, so
 * the order inside each part survives. An offline agent's session list is
 * unreachable, which makes it the wrong thing to default a fresh browser to.
 */
export function onlineFirst<T extends { online: boolean }>(agents: readonly T[]): T[] {
  return [...agents].sort((a, b) => Number(b.online) - Number(a.online));
}

function toAgents(rows: readonly AgentSummary[]): Agent[] {
  return onlineFirst(
    rows
      // An agent ID that no agent can have is refused where it enters: the row
      // is not shown, so nothing pins it, connects to it or calls it.
      .filter((agent) => isValidAgentId(agent.agent_id))
      .map((agent) => ({
        agentId: agent.agent_id,
        name: agent.name,
        online: agent.online,
        createdAt: agent.created_at,
        lastSeenAt: agent.last_seen_at,
        agentVersion: agent.agent_version ?? null,
        agentProtocolVersion: agent.agent_protocol_version ?? null,
        supportsDeviceOrders: agent.supports_device_orders ?? false,
        strictMode: agent.strict_mode ?? false,
      })),
  );
}

export async function listAgents(): Promise<Agent[]> {
  const { data, error, response } = await relayClient.GET('/api/agents');
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return toAgents(data);
}

/**
 * Save the account's order of its agents, first to last. The server answers
 * with the list in that order and pushes `agent_order.updated` to the other
 * devices.
 */
export async function reorderAgents(agentIds: readonly string[]): Promise<Agent[]> {
  const { data, error, response } = await relayClient.PUT('/api/agents/order', {
    body: { agent_ids: [...agentIds] },
  });
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return toAgents(data);
}

/**
 * Remove an agent from the account. Mobaide stays on the computer: the relay
 * cannot delete an install, and a browser cannot order it.
 */
export async function deleteAgent(agentId: string): Promise<void> {
  const { error, response } = await relayClient.DELETE('/api/agents/{agent_id}', {
    params: { path: { agent_id: agentId } },
  });
  if (error !== undefined) {
    throw toApiError(response, error);
  }
}

/** The relay answered a pairing with an agent ID that no agent can have. */
export class InvalidAgentIdError extends Error {
  constructor() {
    super('The server sent an agent ID that is not valid. Pairing stopped.');
    this.name = 'InvalidAgentIdError';
  }
}

function checkedAgentId(agentId: string): string {
  if (!isValidAgentId(agentId)) throw new InvalidAgentIdError();
  return agentId;
}

export interface PairingClaimResult {
  agentId: string;
  agentFriendlyName: string;
  /**
   * Tri-state, and `null` must never be collapsed to `false`: an older relay
   * omits the field entirely. It says whether the credential push reached the
   * agent's open pairing WebSocket or was staged for its next reconnect, and it
   * is a diagnostic that refines the timeout copy — never proof of pairing.
   * Only `agent.status_changed` with `online: true` is authoritative.
   */
  wsDelivered: boolean | null;
}

/**
 * Consume a pairing nonce for this account.
 *
 * No token comes back — the relay signs the credentials and pushes them to the
 * agent over its pairing WebSocket, so nothing secret ever reaches the browser.
 * The device fields are the same three `agentTokens.mint` sends, which is what
 * registers this browser on the devices screen alongside the phones.
 */
export async function claimPairing(
  nonce: string,
  trustKeyFp: string,
): Promise<PairingClaimResult> {
  const { data, error, response } = await relayClient.POST('/api/pairing/claim', {
    body: {
      nonce,
      trust_key_fp: trustKeyFp,
      mobile_device_id: getDeviceId(),
      mobile_device_name: getDeviceName(),
      platform: DEVICE_PLATFORM,
    },
  });
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return {
    agentId: checkedAgentId(data.agent_id),
    agentFriendlyName: data.agent_friendly_name,
    wsDelivered: data.ws_delivered ?? null,
  };
}

export interface TrustPin {
  relayUrl: string;
  relayTrustKeyFp: string;
  /** `null` until this account completes its first pairing. */
  accountTrustKeyFp: string | null;
}

/**
 * Read the relay's current signing fingerprint and this account's recorded pin.
 *
 * Display and comparison only. It deliberately does not feed `pinTrustKey`: a
 * local pin records what the user personally vouched for, and a value the relay
 * hands out is exactly what a compromised relay would forge. Enforcement of the
 * account pin lives on the server, where a wiped browser cannot lose it.
 */
export async function fetchTrustPin(): Promise<TrustPin> {
  const { data, error, response } = await relayClient.GET('/api/pairing/trust-pin');
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return {
    relayUrl: data.relay_url,
    relayTrustKeyFp: data.relay_trust_key_fp,
    accountTrustKeyFp: data.account_trust_key_fp ?? null,
  };
}
