// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { ParsedPairingPayloadV2 } from '../../protocol/pairingPayload';
import { checkEnrolmentCode } from './enrolmentCheck';
import { ENROLMENT_OTHER_SERVER_MESSAGE, ENROLMENT_UNKNOWN_AGENT_MESSAGE } from './pairCopy';

/**
 * PROTOCOL.md "Secure channel pairing code version 2": an enrolment code needs
 * a computer of the signed-in account, and nothing about its relay URL. The
 * URL that a computer knows for the relay often differs from the one a browser
 * uses for the same relay, so it only selects an error text.
 */
const ORIGIN = 'http://localhost:5173';
const AGENTS = [{ agentId: 'agent-1', name: 'Workstation' }];

const code = (over: Partial<ParsedPairingPayloadV2> = {}): ParsedPairingPayloadV2 => ({
  version: 'MOBA2',
  relayUrl: 'http://10.0.2.2:8000',
  nonce: '',
  trustKeyFp: 'ff'.repeat(32),
  expUnix: 2_999_999_999,
  agentKey: 'a1'.repeat(32),
  pairingSecret: 'b2'.repeat(32),
  agentId: 'agent-1',
  ...over,
});

describe('checkEnrolmentCode', () => {
  // The relay URL of a code is free text that anybody can put into a link.
  it('never puts the relay URL of the code into a message', async () => {
    const crafted = 'https://evil.example/Call-0800-HELP-to-unlock-your-account';
    for (const serverRelayUrl of ['https://relay.example', null]) {
      for (const agentId of ['agent-9', 'agent-1']) {
        const state = await checkEnrolmentCode(
          code({ agentId, relayUrl: crafted, agentKey: agentId === 'agent-1' ? 'zz' : 'a1'.repeat(32) }),
          AGENTS,
          serverRelayUrl,
          ORIGIN,
        );
        if (state.kind !== 'error') throw new Error(`unexpected state ${state.kind}`);
        expect(state.message).not.toContain('evil.example');
        expect(state.message).not.toContain('0800');
      }
    }
  });

  it.each([
    ['the server URL is not known', null],
    ['the server names itself by another URL', 'https://relay.example'],
    ['the server URL is the one of the code', 'http://10.0.2.2:8000/'],
  ])('takes the code of a computer of this account when %s', async (_name, serverRelayUrl) => {
    const state = await checkEnrolmentCode(code(), AGENTS, serverRelayUrl, ORIGIN);

    expect(state.kind).toBe('confirmingEnrolment');
    if (state.kind !== 'confirmingEnrolment') return;
    expect(state.friendlyName).toBe('Workstation');
    expect(state.fingerprint).toMatch(/^([0-9a-f]{4} ){15}[0-9a-f]{4}$/);
  });

  it('says "a different server" only when the server URL is known and differs', async () => {
    const stranger = code({ agentId: 'agent-9' });

    const known = await checkEnrolmentCode(stranger, AGENTS, 'https://relay.example', ORIGIN);
    expect(known).toEqual({ kind: 'error', message: 'This code is for a different server.' });
    expect(ENROLMENT_OTHER_SERVER_MESSAGE).toBe('This code is for a different server.');

    // A lookup that failed can never say so, and neither can a URL that matches.
    const notInAccount = { kind: 'error', message: ENROLMENT_UNKNOWN_AGENT_MESSAGE };
    expect(await checkEnrolmentCode(stranger, AGENTS, null, ORIGIN)).toEqual(notInAccount);
    expect(await checkEnrolmentCode(stranger, AGENTS, 'HTTP://10.0.2.2:8000/', ORIGIN)).toEqual(
      notInAccount,
    );
    expect(
      await checkEnrolmentCode(code({ agentId: 'agent-9', relayUrl: ORIGIN }), AGENTS, 'https://relay.example', ORIGIN),
    ).toEqual(notInAccount);
  });
});
