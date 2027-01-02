import {
  agentEncryption,
  supportsSecureChannel,
  type EncryptionFacts,
  type EncryptionSubject,
} from './encryptionState';

export interface PromptSubject extends EncryptionSubject {
  name: string;
}

export interface EnrolmentCandidate {
  agentId: string;
  name: string;
}

/**
 * The computers that the prompt of a device without a key names (PROTOCOL.md
 * "Secure channel client rules"), in the order of the list: no pin under any
 * account of this device, and a version that can use the secure channel. None
 * while the keys of the account are not loaded or cannot be read, and none that
 * this device holds an approval for or that the user was asked about already.
 */
export function enrolmentCandidates(
  agents: readonly PromptSubject[],
  facts: EncryptionFacts,
  asked: ReadonlySet<string>,
): EnrolmentCandidate[] {
  if (facts.keys !== 'ready') return [];
  const candidates: EnrolmentCandidate[] = [];
  const seen = new Set<string>();
  for (const agent of agents) {
    const { agentId } = agent;
    if (seen.has(agentId) || asked.has(agentId)) continue;
    seen.add(agentId);
    if (facts.approvalTickets?.has(agentId) === true || facts.approvalPending?.has(agentId) === true) {
      continue;
    }
    // A computer that never connected has no version yet: it waits for the next prompt.
    if (!supportsSecureChannel(agent.agentProtocolVersion)) continue;
    if (agentEncryption(agent, facts).kind === 'notEnrolled') {
      candidates.push({ agentId, name: agent.name });
    }
  }
  return candidates;
}

/**
 * The computers of an open prompt that still need it. One that left the
 * candidates, for example enrolled in another tab, leaves the prompt.
 */
export function remainingCandidates(
  shown: readonly EnrolmentCandidate[],
  current: readonly EnrolmentCandidate[],
): EnrolmentCandidate[] {
  const now = new Set(current.map((candidate) => candidate.agentId));
  return shown.filter((candidate) => now.has(candidate.agentId));
}
