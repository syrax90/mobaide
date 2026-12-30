// @vitest-environment node
import { QueryClient } from '@tanstack/react-query';
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../api/agentRepository';
import { fakeEventTarget } from '../realtime/__testing__/fakeEventTarget';
import { FakeSocket } from '../realtime/__testing__/fakeSocket';
import type { SecureSocketRequest } from './secureConnect';

/**
 * The transport of the agent API client, on a real key store: which calls go
 * on the proxy route, which on the request channel, and which nowhere. The
 * secure connection itself is a fake.
 */
const connect = vi.hoisted((): { requests: unknown[]; secure: { onopen: (() => void) | null }[] } => ({
  requests: [],
  secure: [],
}));

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve('agent-token'),
  clearAgentToken: () => undefined,
}));

vi.mock('../api/agentRepository', () => ({ listAgents: vi.fn() }));

vi.mock('./secureConnect', () => ({
  wrapSecureSocket: (request: unknown) => {
    connect.requests.push(request);
    const socket = { onopen: null, onmessage: null, onclose: null, send: () => undefined, close: () => undefined };
    connect.secure.push(socket);
    return socket;
  },
}));

const { listAgents } = await import('../api/agentRepository');
const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const {
  BLOCKED_DETAIL,
  ROUTE_REFUSED_DETAIL,
  openRequestChannelForTicket,
  resetRequestChannels,
  secureAgentTransport,
  setRequestSocketFactory,
} = await import('./requestTransport');
const { holdApprovalTicket, installSecureChannelRuntime, resolveAgentSecurity } = await import(
  './runtime'
);
const { forgetStrictRefusals, setStrictModeHints, watchAgentListForStrictHints } = await import(
  './strictMode'
);
const { STRICT_REQUIRED_DETAIL } = await import('./refusals');
const { Purpose } = await import('./secureChannel');

const USER = 'user-1';
const AGENT = 'agent-1';
const CALL = 'https://app.test/proxy/agent-1/api/sessions';

let store: InstanceType<typeof SecureChannelKeyStore>;
let sockets: FakeSocket[];
let fetched: Request[];
let stopHints: (() => void) | null = null;

beforeEach(() => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  vi.stubGlobal('window', { ...fakeEventTarget(), location: { origin: 'https://app.test' } });
  fetched = [];
  vi.stubGlobal('fetch', (request: Request) => {
    fetched.push(request);
    return Promise.resolve(new Response('"from the proxy route"', { status: 200 }));
  });
  connect.requests.length = 0;
  connect.secure.length = 0;
  sockets = [];
  setRequestSocketFactory((url) => {
    const socket = new FakeSocket(url);
    sockets.push(socket);
    return socket;
  });
  store = new SecureChannelKeyStore(new IDBFactory());
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => USER,
    x25519Supported: () => Promise.resolve(true),
  });
});

afterEach(() => {
  stopHints?.();
  stopHints = null;
  forgetStrictRefusals(null);
  setStrictModeHints([]);
  vi.useRealTimers();
  resetRequestChannels();
  setRequestSocketFactory(null);
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const detailOf = async (response: Response): Promise<unknown> =>
  ((await response.json()) as { detail?: unknown }).detail;

describe('secureAgentTransport', () => {
  it('sends a call to an agent that no account pinned on the proxy route as it is', async () => {
    const request = new Request(CALL);

    const response = await secureAgentTransport(AGENT, request);

    expect(await response.json()).toBe('from the proxy route');
    expect(fetched).toEqual([request]);
    expect(sockets).toEqual([]);
  });

  it('sends one plaintext call in 30 seconds to an agent in strict mode and answers the others itself', async () => {
    vi.stubGlobal('fetch', (request: Request) => {
      fetched.push(request);
      return Promise.resolve(Response.json({ detail: 'secure_channel_required' }, { status: 403 }));
    });

    const first = await secureAgentTransport(AGENT, new Request(CALL));
    const held = await secureAgentTransport(AGENT, new Request(CALL));

    expect([first.status, held.status]).toEqual([403, 403]);
    // Callers get the user text, not the relay's code, from both answers.
    expect(await detailOf(first)).toBe(STRICT_REQUIRED_DETAIL);
    expect(await detailOf(held)).toBe(STRICT_REQUIRED_DETAIL);
    expect(fetched).toHaveLength(1);
  });

  it('sends no plaintext call while the agent list says strict mode, and the next call goes once it no longer does', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    setStrictModeHints([AGENT]);

    const first = await secureAgentTransport(AGENT, new Request(CALL));
    // No try in each 30 seconds either, while the hint holds.
    vi.setSystemTime(Date.now() + 31_000);
    const later = await secureAgentTransport(AGENT, new Request(CALL));
    vi.useRealTimers();

    expect([first.status, later.status]).toEqual([403, 403]);
    expect(await detailOf(later)).toBe(STRICT_REQUIRED_DETAIL);
    expect(fetched).toEqual([]);

    setStrictModeHints([]);
    const sent = await secureAgentTransport(AGENT, new Request(CALL));

    expect(await sent.json()).toBe('from the proxy route');
    expect(fetched).toHaveLength(1);
  });

  it.each([
    { name: 'says no strict mode', strictMode: false },
    { name: 'says strict mode', strictMode: true },
  ])('chooses the route only once the first agent list answered: a pin that came during the wait wins when the list $name for that agent, and the hint still holds back an agent with no pin', async ({ strictMode }) => {
    const list = [
      { agentId: AGENT, strictMode },
      { agentId: 'agent-2', strictMode: true },
    ] as Agent[];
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
    const caller = new AbortController();

    // The page just loaded: the call found no pin and waits for the agent list.
    const pending = secureAgentTransport(AGENT, new Request(CALL, { signal: caller.signal }));
    await vi.waitFor(() => expect(listAgents).toHaveBeenCalledTimes(1), { interval: 2 });
    const held = secureAgentTransport(
      'agent-2',
      new Request('https://app.test/proxy/agent-2/api/sessions'),
    );
    await store.pinAgentKey(USER, AGENT, (await generateKeyPair()).publicKey);
    answer(list);
    await vi.waitFor(() => expect(connect.requests).toHaveLength(1), { interval: 2 });
    const refused = await held;

    expect(sockets.map((socket) => socket.url)).toEqual([
      'wss://app.test/relay/ws/secure/agent-1/requests?token=agent-token',
    ]);
    expect(refused.status).toBe(403);
    expect(await detailOf(refused)).toBe(STRICT_REQUIRED_DETAIL);
    expect(fetched).toEqual([]);

    caller.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    expect(fetched).toEqual([]);
  });

  it('reads the pins of the agent again only when the call waited for the first agent list', async () => {
    let answer: (agents: Agent[]) => void = () => undefined;
    vi.mocked(listAgents)
      .mockClear()
      .mockResolvedValue([])
      .mockReturnValueOnce(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
    stopHints = watchAgentListForStrictHints(new QueryClient());
    const reads = vi.spyOn(store, 'pinsForAgent');

    const waiting = secureAgentTransport(AGENT, new Request(CALL));
    await vi.waitFor(() => expect(listAgents).toHaveBeenCalledTimes(1), { interval: 2 });
    answer([{ agentId: AGENT, strictMode: false } as Agent]);
    await waiting;
    const readsOfTheWaitingCall = reads.mock.calls.length;
    await secureAgentTransport(AGENT, new Request(CALL));
    const readsOnceTheListAnswered = reads.mock.calls.length - readsOfTheWaitingCall;

    expect([readsOfTheWaitingCall, readsOnceTheListAnswered]).toEqual([2, 1]);
    expect(fetched).toHaveLength(2);
  });

  it('sends a call to a pinned agent on the request channel and never on the proxy route', async () => {
    const agentKey = (await generateKeyPair()).publicKey;
    await store.pinAgentKey(USER, AGENT, agentKey);
    const caller = new AbortController();

    const pending = secureAgentTransport(AGENT, new Request(CALL, { signal: caller.signal }));
    await vi.waitFor(() => expect(connect.requests).toHaveLength(1), { interval: 2 });

    expect(sockets.map((socket) => socket.url)).toEqual([
      'wss://app.test/relay/ws/secure/agent-1/requests?token=agent-token',
    ]);
    const secure = connect.requests[0] as SecureSocketRequest;
    expect(secure.purpose).toBe(Purpose.requests);
    expect(secure.agentKey).toEqual(agentKey);
    expect(fetched).toEqual([]);

    caller.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    expect(fetched).toEqual([]);
  });

  it('answers 503 and sends nothing when another account of this device pinned the agent', async () => {
    await store.pinAgentKey('user-2', AGENT, (await generateKeyPair()).publicKey);

    const response = await secureAgentTransport(AGENT, new Request(CALL));

    expect(response.status).toBe(503);
    expect(await detailOf(response)).toBe(BLOCKED_DETAIL.otherAccount);
    expect(fetched).toEqual([]);
    expect(sockets).toEqual([]);
  });

  it('answers 503 and sends nothing when the keys cannot be read', async () => {
    vi.spyOn(store, 'pinsForAgent').mockRejectedValue(new Error('disk'));

    const response = await secureAgentTransport(AGENT, new Request(CALL));

    expect(response.status).toBe(503);
    expect(await detailOf(response)).toBe(BLOCKED_DETAIL.keysUnreadable);
    expect(fetched).toEqual([]);
    expect(sockets).toEqual([]);
  });

  it('refuses a request that is not exactly a call to this agent, also with no pin', async () => {
    for (const url of [
      'https://app.test/proxy/agent-2/api/sessions',
      'https://app.test/proxy/agent-1/other/sessions',
      'https://app.test/proxy/agent-1/api/sessions/a%2Fb',
      'https://app.test/api/agents',
    ]) {
      const response = await secureAgentTransport(AGENT, new Request(url));

      expect(response.status, url).toBe(503);
      expect(await detailOf(response), url).toBe(ROUTE_REFUSED_DETAIL);
    }
    expect(fetched).toEqual([]);
    expect(sockets).toEqual([]);
  });

  it('carries the approval ticket in the open request of the requests connection, until the agent took it', async () => {
    const ticket = 'dGlja2V0LW9uZQ';
    const agentKey = (await generateKeyPair()).publicKey;
    // Sign-in makes the device key.
    await resolveAgentSecurity(AGENT);
    await store.pinAgentKey(USER, AGENT, agentKey);
    const deviceKey = await store.deviceKey(USER);
    if (deviceKey === null) throw new Error('the device key is not stored');
    expect(await holdApprovalTicket(USER, AGENT, agentKey, deviceKey, ticket, 'Pixel 8')).toBe(true);

    // No call waits: the connection opens only for the ticket.
    const carrying = openRequestChannelForTicket(AGENT);
    await vi.waitFor(() => expect(connect.requests).toHaveLength(1), { interval: 2 });
    const first = connect.requests[0] as SecureSocketRequest;

    expect(sockets.map((socket) => socket.url)).toEqual([
      'wss://app.test/relay/ws/secure/agent-1/requests?token=agent-token',
    ]);
    expect(first.purpose).toBe(Purpose.requests);
    expect(first.approvalTicket).toBe(ticket);
    expect(first.pairingSecret).toBeUndefined();

    // The agent took the ticket: the open result is ok.
    first.onOutcome({ kind: 'handshakeDone' });
    first.onOutcome({ kind: 'opened' });
    connect.secure[0]?.onopen?.();
    await carrying;
    await vi.waitFor(async () => expect(await store.approvalTicket(USER, AGENT)).toBeNull(), {
      interval: 2,
    });

    // The connection closes. Nothing opens for a ticket that is gone, and the
    // open request of the next call has none.
    resetRequestChannels(AGENT);
    await openRequestChannelForTicket(AGENT);
    expect(connect.requests).toHaveLength(1);
    const caller = new AbortController();
    const pending = secureAgentTransport(AGENT, new Request(CALL, { signal: caller.signal }));
    await vi.waitFor(() => expect(connect.requests).toHaveLength(2), { interval: 2 });

    expect((connect.requests[1] as SecureSocketRequest).approvalTicket).toBeUndefined();
    expect(fetched).toEqual([]);

    caller.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
  });
});
