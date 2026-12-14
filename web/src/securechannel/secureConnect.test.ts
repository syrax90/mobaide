// @vitest-environment node
import { QueryClient } from '@tanstack/react-query';
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../api/agentRepository';
import { FakeSocket, settle } from '../realtime/__testing__/fakeSocket';
import type { ChannelTarget } from '../realtime/webSocketChannel';

/**
 * Where a realtime channel of an agent connects, on a real key store. This is
 * the one place that chooses between the plaintext route and the secure route.
 */
const auth = vi.hoisted((): { token: string | null } => ({ token: 'agent-token' }));

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve(auth.token),
}));

// The secure socket is a fake that keeps what it was built with: the test
// reads the open request that each connection would send.
const built = vi.hoisted((): { deviceId: string; openRequests: unknown[] } => ({
  deviceId: '0f8fad5b-d9cb-469f-a165-70867728950e',
  openRequests: [],
}));

vi.mock('../api/agentRepository', () => ({ listAgents: vi.fn() }));

vi.mock('../auth/deviceIdentity', () => ({
  DEVICE_PLATFORM: 'web',
  getDeviceId: () => built.deviceId,
  getDeviceName: () => 'Chrome on macOS',
}));

vi.mock('./secureSocket', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./secureSocket')>();
  class RecordedSocket {
    constructor(options: { openRequest: unknown }) {
      built.openRequests.push(options.openRequest);
    }
  }
  return { ...actual, SecureSocket: RecordedSocket };
});

const { listAgents } = await import('../api/agentRepository');
const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const {
  holdApprovalTicket,
  installSecureChannelRuntime,
  resolveAgentSecurity,
  setApprovalTicketCarrier,
} = await import('./runtime');
const { Purpose } = await import('./secureChannel');
const { agentChannelTarget, wrapSecureSocket } = await import('./secureConnect');
const { setStrictModeHints, watchAgentListForStrictHints } = await import('./strictMode');

const BASE = 'https://app.test';
const USER = 'user-1';
const AGENT = 'agent-1';

let store: InstanceType<typeof SecureChannelKeyStore>;
let userId: string | null;
let stopHints: (() => void) | null = null;

beforeEach(() => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  auth.token = 'agent-token';
  built.openRequests.length = 0;
  userId = USER;
  store = new SecureChannelKeyStore(new IDBFactory());
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => userId,
    x25519Supported: () => Promise.resolve(true),
  });
});

afterEach(() => {
  stopHints?.();
  stopHints = null;
  setStrictModeHints([]);
  setApprovalTicketCarrier(null);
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

  it('opens no plaintext connection while the agent list says strict mode, and a pin wins over it', async () => {
    const events = { agentId: AGENT, purpose: Purpose.events };
    setStrictModeHints([AGENT]);
    const held = await agentChannelTarget(BASE, events);
    setStrictModeHints([]);
    const released = await agentChannelTarget(BASE, events);
    setStrictModeHints([AGENT]);
    await pin(USER);

    const pinned = await agentChannelTarget(BASE, events);

    expect(held).toBeNull();
    expect(released).toBe('wss://app.test/relay/ws/events/agent-1?token=agent-token');
    if (pinned === null || typeof pinned === 'string') {
      throw new Error(`a pinned agent got ${String(pinned)}`);
    }
    expect(pinned.url).toBe('wss://app.test/relay/ws/secure/agent-1/events?token=agent-token');
  });

  it.each([
    { name: 'says no strict mode', strictMode: false },
    { name: 'says strict mode', strictMode: true },
  ])('gives the secure route to an agent pinned while the connection waited for the first agent list that $name', async ({ strictMode }) => {
    const list = [{ agentId: AGENT, strictMode }] as Agent[];
    let answer: (agents: Agent[]) => void = () => undefined;
    vi.mocked(listAgents)
      .mockClear()
      .mockResolvedValue(list)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
    stopHints = watchAgentListForStrictHints(new QueryClient());

    // The page just loaded: the connection found no pin and waits for the agent list.
    const pending = agentChannelTarget(BASE, { agentId: AGENT, purpose: Purpose.events });
    await vi.waitFor(() => expect(listAgents).toHaveBeenCalledTimes(1), { interval: 2 });
    await pin(USER);
    answer(list);
    const target = await pending;

    if (target === null || typeof target === 'string') {
      throw new Error(`an agent pinned during the wait got ${String(target)}`);
    }
    expect(target.url).toBe('wss://app.test/relay/ws/secure/agent-1/events?token=agent-token');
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

  it('opens after the requests connection that carries a held approval ticket, and sends no ticket itself', async () => {
    const ticket = 'dGlja2V0LW9uZQ';
    const agentKey = (await generateKeyPair()).publicKey;
    // Sign-in makes the device key.
    await resolveAgentSecurity(AGENT);
    await store.pinAgentKey(USER, AGENT, agentKey);
    const deviceKey = await store.deviceKey(USER);
    if (deviceKey === null) throw new Error('the device key is not stored');
    const carrier = { agents: [] as string[], attemptEnded: (): void => undefined };
    setApprovalTicketCarrier((agentId) => {
      carrier.agents.push(agentId);
      return new Promise<void>((resolve) => {
        carrier.attemptEnded = resolve;
      });
    });
    const events = { agentId: AGENT, purpose: Purpose.events } as const;

    // No ticket: nothing is carried first.
    expect(await agentChannelTarget(BASE, events)).not.toBeNull();
    expect(carrier.agents).toEqual([]);

    expect(await holdApprovalTicket(USER, AGENT, agentKey, deviceKey, ticket, 'Pixel 8')).toBe(true);
    let target: string | ChannelTarget | null | undefined;
    const pending = agentChannelTarget(BASE, events).then((result) => {
      target = result;
    });
    await vi.waitFor(() => expect(carrier.agents).toEqual([AGENT]), { interval: 2 });
    await settle();
    expect(target).toBeUndefined();

    // The attempt ended and the agent did not take the ticket (it is offline):
    // the connection opens, and the ticket stays for the next `requests` connection.
    carrier.attemptEnded();
    await pending;
    if (target === undefined || target === null || typeof target === 'string') {
      throw new Error(`a pinned agent got ${String(target)}`);
    }
    target.wrap?.(new FakeSocket(target.url), () => undefined);
    wrapSecureSocket({
      raw: new FakeSocket('wss://app.test/relay/ws/secure/agent-1/requests?token=agent-token'),
      agentId: AGENT,
      purpose: Purpose.requests,
      deviceKey,
      agentKey,
      approvalTicket: ticket,
      onOutcome: () => undefined,
    });

    expect(built.openRequests).toEqual([
      { device_id: built.deviceId },
      { device_id: built.deviceId, approval_ticket: ticket },
    ]);
    expect((await store.approvalTicket(USER, AGENT))?.ticket).toBe(ticket);
  });
});
