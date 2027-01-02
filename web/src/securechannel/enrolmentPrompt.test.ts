// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { EncryptionFacts } from './encryptionState';
import {
  enrolmentCandidates,
  remainingCandidates,
  type EnrolmentCandidate,
  type PromptSubject,
} from './enrolmentPrompt';

const candidate = (agentId: string): EnrolmentCandidate => ({ agentId, name: agentId });

const computer = (agentId: string, agentProtocolVersion: number | null = 8): PromptSubject => ({
  agentId,
  name: agentId,
  online: true,
  agentProtocolVersion,
});

const facts = (over: Partial<EncryptionFacts> = {}): EncryptionFacts => ({
  keys: 'ready',
  pinned: new Map(),
  notEnrolled: new Set(),
  handshakeFailures: new Map(),
  ...over,
});

describe('enrolmentCandidates', () => {
  it('names the computers that an approval can open for this browser, in the order of the list', () => {
    const computers = [
      computer('offline'),
      computer('pinned'),
      computer('too-old', 7),
      computer('never-connected', null),
      computer('has-ticket'),
      computer('asked'),
      computer('desk', 9),
    ];

    expect(
      enrolmentCandidates(
        computers,
        facts({
          pinned: new Map([['pinned', 'aaaa bbbb']]),
          approvalTickets: new Map([['has-ticket', 'Pixel 8']]),
        }),
        new Set(['asked']),
      ),
    ).toEqual([candidate('offline'), candidate('desk')]);
  });

  it('names none while the keys of the account are not known', () => {
    for (const keys of ['loading', 'unreadable', 'unsupported'] as const) {
      expect(enrolmentCandidates([computer('desk')], facts({ keys }), new Set()), keys).toEqual([]);
    }
  });
});

describe('remainingCandidates', () => {
  it('drops a named computer that left, and names no new one', () => {
    const shown = [candidate('desk'), candidate('laptop'), candidate('old')];
    const current = [candidate('laptop'), candidate('desk'), candidate('new')];

    expect(remainingCandidates(shown, current)).toEqual([candidate('desk'), candidate('laptop')]);
  });
});
