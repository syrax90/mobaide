// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { UserSession } from '../auth/sessionTransport';
import { stubWebStorage } from '../test/localStorageStub';

// Before importing anything that captures either global.
stubWebStorage('sessionStorage');
stubWebStorage('localStorage');

const { bootstrapSession, resetSessionBootstrap, useSessionStore } = await import(
  '../auth/sessionStore'
);
const { resetSessionTransport } = await import('../auth/sessionTransport');
const { installSecureChannel } = await import('./install');
const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const { ORDER_PATHS, orderQueueStore } = await import('./orderQueue');
const { installSecureChannelRuntime, resolveAgentSecurity, useSecureChannelStore } = await import(
  './runtime'
);

/**
 * One browser, two accounts, wired as in `main.tsx`: only an account deletion
 * takes the encrypted computers of an account away from this browser.
 */

const AGENT = 'agent-1';

function session(userId: string): UserSession {
  return {
    accessToken: `access-${userId}`,
    userId,
    email: `${userId}@example.com`,
    role: 'viewer',
    scheduledDeletionAt: null,
  };
}

async function peerTabSignsOut(): Promise<void> {
  const peer = new BroadcastChannel('mobaide-session');
  peer.postMessage({ type: 'logout', reason: 'manual', userId: 'user-1' });
  await vi.waitFor(() => expect(useSessionStore.getState().session).toBeNull(), { interval: 2 });
  peer.close();
}

const { markUserLoggedIn, invalidateUserSession } = useSessionStore.getState();

beforeEach(() => {
  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  vi.stubGlobal('fetch', () => Promise.resolve(new Response(null, { status: 204 })));
});

afterEach(() => {
  installSecureChannelRuntime(null);
  resetSessionTransport();
  resetSessionBootstrap();
  sessionStorage.clear();
  localStorage.clear();
  useSessionStore.setState({ authState: { kind: 'unauthenticated' }, session: null });
});

describe('the encrypted computers of an account', () => {
  it.each<[string, () => void | Promise<void>]>([
    ['a sign-out', () => invalidateUserSession('manual')],
    ['a sign-out in another tab', peerTabSignsOut],
    ['an expired session', () => invalidateUserSession('tokenRejected')],
    ['a removed account', () => invalidateUserSession('accountRemoved')],
  ])('are still encrypted after %s and the session of another account', async (_name, end) => {
    installSecureChannel();
    await bootstrapSession();
    markUserLoggedIn(session('user-1'));
    await resolveAgentSecurity(AGENT);
    const store = new SecureChannelKeyStore();
    const agentKey = (await generateKeyPair()).publicKey;
    await store.pinAgentKey('user-1', AGENT, agentKey);
    const before = await resolveAgentSecurity(AGENT);
    if (before.mode !== 'secure') throw new Error(`unexpected mode ${before.mode}`);
    const orders = orderQueueStore(localStorage);
    orders.append('user-1', {
      agent_id: AGENT,
      path: ORDER_PATHS.remove,
      body: { device_id: 'x' },
      request_id: 'r-1',
      created_at: Date.now(),
    });

    await end();
    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'signedOut' });

    // The other account gets nothing of the first one, and no plaintext to its computer.
    markUserLoggedIn(session('user-2'));
    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'otherAccount' });
    expect(useSecureChannelStore.getState().pinned.size).toBe(0);
    expect(orders.read('user-2')).toEqual([]);
    invalidateUserSession('manual');

    markUserLoggedIn(session('user-1'));
    const after = await resolveAgentSecurity(AGENT);

    if (after.mode !== 'secure') throw new Error(`unexpected mode ${after.mode}`);
    expect(after.agentKey).toEqual(agentKey);
    // The computer knows this browser by its device key: a new one is not enrolled there.
    expect(after.deviceKey.publicKey).toEqual(before.deviceKey.publicKey);
    expect([...useSecureChannelStore.getState().pinned.keys()]).toEqual([AGENT]);
    expect(orders.read('user-1').map((order) => order.request_id)).toEqual(['r-1']);
  });
});
