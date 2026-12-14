// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { regroupCandidates, type EnrolmentCandidate } from './enrolmentPrompt';

const candidate = (agentId: string, strict: boolean): EnrolmentCandidate => ({
  agentId,
  name: agentId,
  strict,
});

describe('regroupCandidates', () => {
  it('moves a named computer whose mode changed, keeps the group of one that left, and names no new one', () => {
    const shown = [candidate('desk', false), candidate('laptop', true), candidate('old', false)];
    const current = [candidate('laptop', false), candidate('desk', true), candidate('new', true)];

    expect(regroupCandidates(shown, current)).toEqual([
      candidate('desk', true),
      candidate('laptop', false),
      candidate('old', false),
    ]);
  });
});
