import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ParsedPairingPayloadV2 } from '../protocol/pairingPayload';
import { stubLocalStorage } from '../test/localStorageStub';

const enrolDevice = vi.hoisted(() => vi.fn());
const markAgentsAsked = vi.hoisted(() => vi.fn(() => Promise.resolve(true)));
vi.mock('./enrol', () => ({ enrolDevice }));
vi.mock('./runtime', () => ({ markAgentsAsked }));

import { useSessionStore } from '../auth/sessionStore';
import { devEnrolmentCode, startDevEnrolment } from './devEnrol';

const code: ParsedPairingPayloadV2 = {
  version: 'MOBA2',
  relayUrl: 'http://127.0.0.1:9000',
  nonce: '',
  trustKeyFp: 'fp',
  expUnix: Math.floor(Date.now() / 1000) + 600,
  agentKey: 'a'.repeat(64),
  pairingSecret: 'b'.repeat(64),
  agentId: '0e295cce-0000-4000-8000-000000000001',
};

function signIn(): void {
  useSessionStore.setState({
    authState: { kind: 'userOnly' },
    session: { userId: 'user-1' } as never,
  });
}

describe('the manual-stack enrolment', () => {
  let stored: Map<string, string>;

  beforeEach(() => {
    stored = stubLocalStorage();
    enrolDevice.mockReset();
    useSessionStore.setState({ authState: { kind: 'unauthenticated' }, session: null });
  });

  it('has no code outside the manual stack', () => {
    expect(devEnrolmentCode()).toBeNull();
  });

  it('waits for the sign-in and does not use the code again after a reload', async () => {
    enrolDevice.mockResolvedValue({ kind: 'enrolled', fingerprint: 'f' });
    startDevEnrolment(code);
    expect(enrolDevice).not.toHaveBeenCalled();

    signIn();
    await vi.waitFor(() => {
      expect(stored.size).toBe(1);
    });
    expect(enrolDevice).toHaveBeenCalledTimes(1);
    expect([...stored.values()].join()).not.toContain(code.pairingSecret);

    startDevEnrolment(code);
    await Promise.resolve();
    expect(enrolDevice).toHaveBeenCalledTimes(1);
  });
});
