// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

/**
 * Where a realtime channel of an agent connects, on a real key store. This is
 * the one place that chooses between the plaintext route and the secure route.
 */
const auth = vi.hoisted((): { token: string | null } => ({ token: 'agent-token' }));

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve(auth.token),
}));

const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const { installSecureChannelRuntime } = await import('./runtime');
const { Purpose } = await import('./secureChannel');
const { agentChannelTarget } = await import('./secureConnect');

const BASE = 'https://app.test';
const USER = 'user-1';
const AGENT = 'agent-1';

let store: InstanceType<typeof SecureChannelKeyStore>;
let userId: string | null;

beforeEach(() => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  auth.token = 'agent-token';
  userId = USER;
  store = new SecureChannelKeyStore(new IDBFactory());
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => userId,
    x25519Supported: () => Promise.resolve(true),
  });
});

afterEach(() => {
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const pin = async (owner: string): Promise<void> => {
  await store.pinAgentKey(owner, AGENT, (await generateKeyPair()).publicKey);
};

describe('agentChannelTarget', () => {
  it('gives an agent that no account pinned its plaintext route', async () => {
    expect(await agentChannelTarget(BASE, { agentId: AGENT, purpose: Purpose.events })).toBe(
      'wss://app.test/relay/ws/events/agent-1?token=agent-token',
    );
  });

  it('gives a pinned agent the secure route, and never a bare plaintext URL', async () => {
    await pin(USER);

    const target = await agentChannelTarget(BASE, {
      agentId: AGENT,
      purpose: Purpose.sessionIo,
      sessionId: 's 1',
    });

    if (target === null || typeof target === 'string') {
      throw new Error(`a pinned agent got ${String(target)}`);
    }
    expect(target.url).toBe(
      'wss://app.test/relay/ws/secure/agent-1/session_io?token=agent-token&session_id=s%201',
    );
  });

  it('opens nothing when another account of this device pinned the agent', async () => {
    await pin('user-2');

    expect(await agentChannelTarget(BASE, { agentId: AGENT, purpose: Purpose.events })).toBeNull();
  });

  it('opens nothing when the keys of a pinned agent cannot be read', async () => {
    await pin(USER);
    vi.spyOn(store, 'pinsForAgent').mockRejectedValue(new Error('disk'));

    expect(await agentChannelTarget(BASE, { agentId: AGENT, purpose: Purpose.events })).toBeNull();
  });

  it('opens nothing without a valid account', async () => {
    for (const noAccount of [null, '', 'user\u0000']) {
      userId = noAccount;

      expect(
        await agentChannelTarget(BASE, { agentId: AGENT, purpose: Purpose.events }),
      ).toBeNull();
    }
  });

  it('opens nothing for an ID that is not valid, also when no account pinned the agent', async () => {
    const refused = [
      { agentId: 'a/b', purpose: Purpose.events },
      { agentId: AGENT, purpose: Purpose.sessionIo, sessionId: 'a/b' },
      { agentId: AGENT, purpose: Purpose.sessionIo, sessionId: 's?1' },
      { agentId: AGENT, purpose: Purpose.sessionIo },
      { agentId: AGENT, purpose: Purpose.events, sessionId: 's1' },
    ] as const;

    for (const spec of refused) {
      expect(await agentChannelTarget(BASE, spec), JSON.stringify(spec)).toBeNull();
    }
  });
});
