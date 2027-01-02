// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fakeEventTarget } from '../realtime/__testing__/fakeEventTarget';
import { FakeSocket } from '../realtime/__testing__/fakeSocket';
import type { SecureSocketRequest } from './secureConnect';

/**
 * The transport of the agent API client, on a real key store: which calls go
 * on the request channel, and which nowhere. No call may reach `fetch`, which
 * is the way to the proxy route. The secure connection itself is a fake.
 */
const connect = vi.hoisted((): { requests: unknown[]; secure: { onopen: (() => void) | null }[] } => ({
  requests: [],
  secure: [],
}));

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve('agent-token'),
  clearAgentToken: () => undefined,
}));

vi.mock('./secureConnect', () => ({
  wrapSecureSocket: (request: unknown) => {
    connect.requests.push(request);
    const socket = { onopen: null, onmessage: null, onclose: null, send: () => undefined, close: () => undefined };
    connect.secure.push(socket);
    return socket;
  },
}));

const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const {
  BLOCKED_DETAIL,
  ROUTE_REFUSED_DETAIL,
  openRequestChannelForTicket,
  resetRequestChannels,
  secureAgentTransport,
  sendAgentRequest,
  setRequestSocketFactory,
} = await import('./requestTransport');
const { holdApprovalTicket, installSecureChannelRuntime, resolveAgentSecurity } = await import(
  './runtime'
);
const { Purpose } = await import('./secureChannel');

const USER = 'user-1';
const AGENT = 'agent-1';
const CALL = 'https://app.test/proxy/agent-1/api/sessions';

let store: InstanceType<typeof SecureChannelKeyStore>;
let sockets: FakeSocket[];
let fetched: Request[];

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
  resetRequestChannels();
  setRequestSocketFactory(null);
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const detailOf = async (response: Response): Promise<unknown> =>
  ((await response.json()) as { detail?: unknown }).detail;

describe('secureAgentTransport', () => {
  it('answers 503 and sends nothing for an agent that no account pinned', async () => {
    const answers = [
      await secureAgentTransport(AGENT, new Request(CALL)),
      await secureAgentTransport(AGENT, new Request(CALL, { method: 'POST', body: '{"cli":"claude"}' })),
    ];

    for (const response of answers) {
      expect(response.status).toBe(503);
      expect(await detailOf(response)).toBe('This computer accepts only encrypted devices.');
    }
    expect(await sendAgentRequest(AGENT, { method: 'GET', path: '/api/secure/devices' })).toEqual({
      status: 503,
      body: { detail: BLOCKED_DETAIL.notEnrolled },
    });
    expect(fetched).toEqual([]);
    expect(sockets).toEqual([]);
  });

  it('sends the next call once this device has a pin, with no reload', async () => {
    expect((await secureAgentTransport(AGENT, new Request(CALL))).status).toBe(503);

    await store.pinAgentKey(USER, AGENT, (await generateKeyPair()).publicKey);
    const caller = new AbortController();
    const pending = secureAgentTransport(AGENT, new Request(CALL, { signal: caller.signal }));
    await vi.waitFor(() => expect(connect.requests).toHaveLength(1), { interval: 2 });

    expect(sockets.map((socket) => socket.url)).toEqual([
      'wss://app.test/relay/ws/secure/agent-1/requests?token=agent-token',
    ]);
    expect(fetched).toEqual([]);
    caller.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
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