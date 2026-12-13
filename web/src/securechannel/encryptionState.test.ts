// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  agentEncryption,
  isBlockingEncryption,
  type EncryptionFacts,
  type EncryptionSubject,
} from './encryptionState';

const FINGERPRINT = 'aaaa bbbb';

const agent = (over: Partial<EncryptionSubject> = {}): EncryptionSubject => ({
  agentId: 'agent-1',
  online: true,
  agentProtocolVersion: 8,
  ...over,
});

const facts = (over: Partial<EncryptionFacts> = {}): EncryptionFacts => ({
  keys: 'ready',
  pinned: new Map(),
  notEnrolled: new Set(),
  handshakeFailures: new Map(),
  ...over,
});

const pinned = new Map([['agent-1', FINGERPRINT]]);

describe('agentEncryption', () => {
  it('offers the secure channel only for a computer that can use it', () => {
    expect(agentEncryption(agent(), facts())).toEqual({ kind: 'canSecure' });
    expect(agentEncryption(agent({ agentProtocolVersion: 7 }), facts())).toEqual({
      kind: 'updateComputer',
    });
    expect(agentEncryption(agent({ agentProtocolVersion: null }), facts())).toEqual({
      kind: 'updateComputer',
    });
  });

  it('blocks an unpinned device of a strict computer, and a pin wins over that hint', () => {
    const strictRequired = new Set(['agent-1']);
    const state = agentEncryption(agent(), facts({ strictRequired }));

    expect(state).toEqual({ kind: 'strictRequired' });
    expect(isBlockingEncryption(state)).toBe(true);
    expect(agentEncryption(agent(), facts({ strictRequired, pinned }))).toEqual({
      kind: 'encrypted',
      fingerprint: FINGERPRINT,
    });
  });

  it('shows a pinned computer as encrypted whatever version the relay reports', () => {
    const state = agentEncryption(agent({ agentProtocolVersion: 7 }), facts({ pinned }));

    expect(state).toEqual({ kind: 'encrypted', fingerprint: FINGERPRINT });
    expect(isBlockingEncryption(state)).toBe(false);
  });

  it('blocks when the keys cannot be read, pinned or not', () => {
    const state = agentEncryption(agent(), facts({ keys: 'unreadable', pinned }));

    expect(state).toEqual({ kind: 'keysUnreadable' });
    expect(isBlockingEncryption(state)).toBe(true);
    expect(agentEncryption(agent(), facts({ keys: 'unreadable' }))).toEqual(state);
  });

  it('blocks a pinned computer in a browser without X25519 and leaves the others on plaintext', () => {
    const state = agentEncryption(agent(), facts({ keys: 'unsupported', pinned }));

    expect(state).toEqual({ kind: 'browserUnsupported', fingerprint: FINGERPRINT });
    expect(isBlockingEncryption(state)).toBe(true);
    expect(agentEncryption(agent(), facts({ keys: 'unsupported' }))).toEqual({
      kind: 'canSecure',
    });
  });

  it('blocks a computer that removed this device', () => {
    const state = agentEncryption(
      agent(),
      facts({ pinned, notEnrolled: new Set(['agent-1']) }),
    );

    expect(state).toEqual({ kind: 'removed', fingerprint: FINGERPRINT });
    expect(isBlockingEncryption(state)).toBe(true);
  });

  it('blocks a computer that has not taken the approval ticket of this device, and gives the reason of a refusal', () => {
    const approvalTickets = new Map([['agent-1', 'Pixel 8']]);
    const notEnrolled = new Set(['agent-1']);
    const approvalRefused = new Map([['agent-1', 'device_removed_later' as const]]);

    // The computer can be offline: the ticket waits on this device.
    const held = agentEncryption(agent({ online: false }), facts({ pinned, approvalTickets }));
    // The connection that carried the ticket got `device_not_enrolled`: not "removed".
    const unread = agentEncryption(agent(), facts({ pinned, approvalTickets, notEnrolled }));
    // After the refusal the computer answers `device_not_enrolled`: the reason says more.
    const refused = agentEncryption(agent(), facts({ pinned, approvalRefused, notEnrolled }));

    expect(held).toEqual({
      kind: 'ticketHeld',
      fingerprint: FINGERPRINT,
      approverName: 'Pixel 8',
      online: false,
    });
    expect(unread).toEqual({
      kind: 'ticketUnread',
      fingerprint: FINGERPRINT,
      approverName: 'Pixel 8',
    });
    expect(refused).toEqual({
      kind: 'approvalRefused',
      fingerprint: FINGERPRINT,
      reason: 'device_removed_later',
    });
    expect([held, unread, refused].map(isBlockingEncryption)).toEqual([true, true, true]);
    // The ticket of a new approval takes the place of an older refusal.
    expect(agentEncryption(agent(), facts({ pinned, approvalRefused, approvalTickets })).kind).toBe(
      'ticketHeld',
    );
  });

  it('says that the key changed only after three failed handshakes with an online computer', () => {
    const failures = (count: number) => facts({ pinned, handshakeFailures: new Map([['agent-1', count]]) });

    expect(agentEncryption(agent(), failures(2)).kind).toBe('encrypted');
    expect(agentEncryption(agent({ online: false }), failures(3)).kind).toBe('encrypted');
    const state = agentEncryption(agent(), failures(3));
    expect(state).toEqual({ kind: 'keyChanged', fingerprint: FINGERPRINT });
    expect(isBlockingEncryption(state)).toBe(true);
  });

  it('shows nothing while the keys of the account load', () => {
    expect(agentEncryption(agent(), facts({ keys: 'loading', pinned }))).toEqual({
      kind: 'loading',
    });
  });
});
