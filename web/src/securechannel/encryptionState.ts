/**
 * The one encryption state that the app shows for a computer, from the keys of
 * this device and from what its connections learned inside the channel.
 */
import { useMemo } from 'react';
import {
  useSecureChannelStore,
  KEY_CHANGED_AFTER_FAILURES,
  type ApprovalRefusalReason,
  type KeysStatus,
} from './runtime';
import { useStrictModeStore } from './strictMode';

export type AgentEncryption =
  /** The keys of the account are still loading: show nothing yet. */
  | { kind: 'loading' }
  | { kind: 'keysUnreadable' }
  /** A pinned agent in a browser without X25519. */
  | { kind: 'browserUnsupported'; fingerprint: string }
  /** The open result said that the agent no longer lists this device. */
  | { kind: 'removed'; fingerprint: string }
  /**
   * A device approval sent the add order through the queue of the approving
   * device, and no connection to the agent has opened since.
   */
  | { kind: 'approvalPending'; fingerprint: string; approverName: string }
  /**
   * This device holds an approval ticket for the agent, and no `requests`
   * connection has brought it there yet.
   */
  | { kind: 'ticketHeld'; fingerprint: string; approverName: string; online: boolean }
  /**
   * The agent answered `device_not_enrolled` to the connection that carried
   * the ticket: it is too old to read one. The ticket stays.
   */
  | { kind: 'ticketUnread'; fingerprint: string; approverName: string }
  /** The open result said that the ticket of this device does not work at the agent. */
  | { kind: 'approvalRefused'; fingerprint: string; reason: ApprovalRefusalReason }
  /** The open result said that the agent refuses browsers. */
  | { kind: 'browsersRefused'; fingerprint: string }
  | { kind: 'keyChanged'; fingerprint: string }
  | { kind: 'encrypted'; fingerprint: string }
  /** Another account of this device pinned a key for this agent: no plaintext. */
  | { kind: 'otherAccount' }
  /**
   * No pin, and the agent refused a plaintext try as an agent in strict mode
   * (PROTOCOL.md "Secure channel strict mode"): only an enrolled device gets in.
   */
  | { kind: 'strictRequired' }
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
  browsersRefused?: ReadonlySet<string>;
  /** Agent ID to the name of the device whose approval is on the way. */
  approvalPending?: ReadonlyMap<string, string>;
  /** Agent ID to the name of the device whose approval ticket this device holds. */
  approvalTickets?: ReadonlyMap<string, string>;
  /** Agent ID to the reason of the open result `approval_refused`. */
  approvalRefused?: ReadonlyMap<string, ApprovalRefusalReason>;
  handshakeFailures: ReadonlyMap<string, number>;
  /** Agents with no pin whose relay said "strict mode" (a hint: it selects text only). */
  strictRequired?: ReadonlySet<string>;
  /** Agents whose entry in the agent list says strict mode (a hint: a pin wins). */
  strictHinted?: ReadonlySet<string>;
}

const SECURE_CHANNEL_MIN_PROTOCOL_VERSION = 8;

/** Whether the agent's build can use the secure channel. A hint from the relay: it selects text only. */
export function supportsSecureChannel(agentProtocolVersion: number | null | undefined): boolean {
  return (agentProtocolVersion ?? 0) >= SECURE_CHANNEL_MIN_PROTOCOL_VERSION;
}

export function agentEncryption(agent: EncryptionSubject, facts: EncryptionFacts): AgentEncryption {
  if (facts.keys === 'loading') return { kind: 'loading' };
  if (facts.keys === 'unreadable') return { kind: 'keysUnreadable' };
  const fingerprint = facts.pinned.get(agent.agentId);
  if (fingerprint === undefined) {
    if (facts.pinnedElsewhere?.has(agent.agentId) === true) return { kind: 'otherAccount' };
    if (
      facts.strictRequired?.has(agent.agentId) === true ||
      facts.strictHinted?.has(agent.agentId) === true
    ) {
      return { kind: 'strictRequired' };
    }
    return supportsSecureChannel(agent.agentProtocolVersion)
      ? { kind: 'canSecure' }
      : { kind: 'updateComputer' };
  }
  if (facts.keys === 'unsupported') return { kind: 'browserUnsupported', fingerprint };
  const ticketApprover = facts.approvalTickets?.get(agent.agentId);
  const approverName = facts.approvalPending?.get(agent.agentId);
  if (ticketApprover !== undefined) {
    if (facts.notEnrolled.has(agent.agentId)) {
      return { kind: 'ticketUnread', fingerprint, approverName: ticketApprover };
    }
  } else {
    // After the refusal the agent answers `device_not_enrolled`: the reason
    // of the refusal says more than "removed".
    const reason = facts.approvalRefused?.get(agent.agentId);
    if (reason !== undefined) return { kind: 'approvalRefused', fingerprint, reason };
    if (facts.notEnrolled.has(agent.agentId)) {
      return approverName === undefined
        ? { kind: 'removed', fingerprint }
        : { kind: 'approvalPending', fingerprint, approverName };
    }
  }
  if (facts.browsersRefused?.has(agent.agentId) === true) {
    return { kind: 'browsersRefused', fingerprint };
  }
  const failures = facts.handshakeFailures.get(agent.agentId) ?? 0;
  if (failures >= KEY_CHANGED_AFTER_FAILURES && agent.online) {
    return { kind: 'keyChanged', fingerprint };
  }
  // Held until the first open result `ok` of the connection that carries
  // the ticket, so also while the computer is offline.
  if (ticketApprover !== undefined) {
    return { kind: 'ticketHeld', fingerprint, approverName: ticketApprover, online: agent.online };
  }
  // The mark goes with the first open result `ok`. Until then the computer
  // may not list this device yet, also while it is offline.
  if (approverName !== undefined) return { kind: 'approvalPending', fingerprint, approverName };
  return { kind: 'encrypted', fingerprint };
}

/** A state in which no connection to the computer can work until the user acts. */
export function isBlockingEncryption(state: AgentEncryption): boolean {
  return (
    state.kind === 'keysUnreadable' ||
    state.kind === 'browserUnsupported' ||
    state.kind === 'otherAccount' ||
    state.kind === 'removed' ||
    state.kind === 'approvalPending' ||
    state.kind === 'ticketHeld' ||
    state.kind === 'ticketUnread' ||
    state.kind === 'approvalRefused' ||
    state.kind === 'browsersRefused' ||
    state.kind === 'keyChanged' ||
    state.kind === 'strictRequired'
  );
}

/** What this device knows about every computer, for `agentEncryption`. */
export function useEncryptionFacts(): EncryptionFacts {
  const keys = useSecureChannelStore((state) => state.keys);
  const pinned = useSecureChannelStore((state) => state.pinned);
  const pinnedElsewhere = useSecureChannelStore((state) => state.pinnedElsewhere);
  const notEnrolled = useSecureChannelStore((state) => state.notEnrolled);
  const browsersRefused = useSecureChannelStore((state) => state.browsersRefused);
  const approvalPending = useSecureChannelStore((state) => state.approvalPending);
  const approvalTickets = useSecureChannelStore((state) => state.approvalTickets);
  const approvalRefused = useSecureChannelStore((state) => state.approvalRefused);
  const handshakeFailures = useSecureChannelStore((state) => state.handshakeFailures);
  const strictRequired = useStrictModeStore((state) => state.refused);
  const strictHinted = useStrictModeStore((state) => state.hinted);
  return useMemo(
    () => ({
      keys,
      pinned,
      pinnedElsewhere,
      notEnrolled,
      browsersRefused,
      approvalPending,
      approvalTickets,
      approvalRefused,
      handshakeFailures,
      strictRequired,
      strictHinted,
    }),
    [
      keys,
      pinned,
      pinnedElsewhere,
      notEnrolled,
      browsersRefused,
      approvalPending,
      approvalTickets,
      approvalRefused,
      handshakeFailures,
      strictRequired,
      strictHinted,
    ],
  );
}

export function useAgentEncryption(agent: EncryptionSubject): AgentEncryption {
  return agentEncryption(agent, useEncryptionFacts());
}
