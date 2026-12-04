/**
 * The one encryption state that the app shows for a computer, from the keys of
 * this device and from what its connections learned inside the channel.
 */
import { useSecureChannelStore, KEY_CHANGED_AFTER_FAILURES, type KeysStatus } from './runtime';

export type AgentEncryption =
  /** The keys of the account are still loading: show nothing yet. */
  | { kind: 'loading' }
  | { kind: 'keysUnreadable' }
  /** A pinned agent in a browser without X25519. */
  | { kind: 'browserUnsupported'; fingerprint: string }
  /** The open result said that the agent no longer lists this device. */
  | { kind: 'removed'; fingerprint: string }
  | { kind: 'keyChanged'; fingerprint: string }
  | { kind: 'encrypted'; fingerprint: string }
  /** Another account of this device pinned a key for this agent: no plaintext. */
  | { kind: 'otherAccount' }
  /** No pin, and the agent can use the secure channel. */
  | { kind: 'canSecure' }
  /** No pin, and the agent is too old, or its version is unknown. */
  | { kind: 'updateComputer' };

export interface EncryptionSubject {
  agentId: string;
  online: boolean;
  /** A hint from the relay. It selects text and never a route. */
  agentProtocolVersion: number | null;
}

export interface EncryptionFacts {
  keys: KeysStatus;
  pinned: ReadonlyMap<string, string>;
  /** Agents that only another account of this device pinned. */
  pinnedElsewhere?: ReadonlySet<string>;
  notEnrolled: ReadonlySet<string>;
  handshakeFailures: ReadonlyMap<string, number>;
}

const SECURE_CHANNEL_MIN_PROTOCOL_VERSION = 8;

export function agentEncryption(agent: EncryptionSubject, facts: EncryptionFacts): AgentEncryption {
  if (facts.keys === 'loading') return { kind: 'loading' };
  if (facts.keys === 'unreadable') return { kind: 'keysUnreadable' };
  const fingerprint = facts.pinned.get(agent.agentId);
  if (fingerprint === undefined) {
    if (facts.pinnedElsewhere?.has(agent.agentId) === true) return { kind: 'otherAccount' };
    return (agent.agentProtocolVersion ?? 0) >= SECURE_CHANNEL_MIN_PROTOCOL_VERSION
      ? { kind: 'canSecure' }
      : { kind: 'updateComputer' };
  }
  if (facts.keys === 'unsupported') return { kind: 'browserUnsupported', fingerprint };
  if (facts.notEnrolled.has(agent.agentId)) return { kind: 'removed', fingerprint };
  const failures = facts.handshakeFailures.get(agent.agentId) ?? 0;
  if (failures >= KEY_CHANGED_AFTER_FAILURES && agent.online) {
    return { kind: 'keyChanged', fingerprint };
  }
  return { kind: 'encrypted', fingerprint };
}

/** A state in which no connection to the computer can work until the user acts. */
export function isBlockingEncryption(state: AgentEncryption): boolean {
  return (
    state.kind === 'keysUnreadable' ||
    state.kind === 'browserUnsupported' ||
    state.kind === 'otherAccount' ||
    state.kind === 'removed' ||
    state.kind === 'keyChanged'
  );
}

export function useAgentEncryption(agent: EncryptionSubject): AgentEncryption {
  const keys = useSecureChannelStore((state) => state.keys);
  const pinned = useSecureChannelStore((state) => state.pinned);
  const pinnedElsewhere = useSecureChannelStore((state) => state.pinnedElsewhere);
  const notEnrolled = useSecureChannelStore((state) => state.notEnrolled);
  const handshakeFailures = useSecureChannelStore((state) => state.handshakeFailures);
  return agentEncryption(agent, { keys, pinned, pinnedElsewhere, notEnrolled, handshakeFailures });
}
