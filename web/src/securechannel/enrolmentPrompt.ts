import { agentEncryption, type EncryptionFacts, type EncryptionSubject } from './encryptionState';

export interface PromptSubject extends EncryptionSubject {
  name: string;
}

export interface EnrolmentCandidate {
  agentId: string;
  name: string;
  /** The computer refuses this device (strict mode), rather than taking it without encryption. */
  strict: boolean;
}

/**
 * The computers that the prompt of a device without a key names (PROTOCOL.md
 * "Secure channel client rules"), in the order of the list: no pin under any
 * account of this device, and the computer can use the secure channel or is
 * in strict mode. None while the keys of the account are not loaded or
 * cannot be read, and none that this device holds an approval for or that
 * the user was asked about already.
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
    const state = agentEncryption(agent, facts);
    if (state.kind === 'canSecure') candidates.push({ agentId, name: agent.name, strict: false });
    else if (state.kind === 'strictRequired') candidates.push({ agentId, name: agent.name, strict: true });
  }
  return candidates;
}

/**
 * The computers of an open prompt, each in its group of now: a mode change
 * while the prompt is open moves the computer to the other group. One that
 * left the candidates, for example enrolled in another tab, leaves the prompt.
 */
export function regroupCandidates(
  shown: readonly EnrolmentCandidate[],
  current: readonly EnrolmentCandidate[],
): EnrolmentCandidate[] {
  const strictNow = new Map(current.map((candidate) => [candidate.agentId, candidate.strict]));
  return shown.flatMap((candidate) => {
    const strict = strictNow.get(candidate.agentId);
    return strict === undefined ? [] : [{ ...candidate, strict }];
  });
}
