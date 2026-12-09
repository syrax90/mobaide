// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeSocket } from '../realtime/__testing__/fakeSocket';
import type { SecureSocketRequest } from './secureConnect';

/**
 * The transport of the agent API client, on a real key store: which calls go
 * on the proxy route, which on the request channel, and which nowhere. The
 * secure connection itself is a fake.
 */
const connect = vi.hoisted((): { requests: unknown[] } => ({ requests: [] }));

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve('agent-token'),
  clearAgentToken: () => undefined,
}));

vi.mock('./secureConnect', () => ({
  wrapSecureSocket: (request: unknown) => {
    connect.requests.push(request);
    return { onopen: null, onmessage: null, onclose: null, send: () => undefined, close: () => undefined };
  },
}));

const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const {
  BLOCKED_DETAIL,
  ROUTE_REFUSED_DETAIL,
  resetRequestChannels,
  secureAgentTransport,
  setRequestSocketFactory,
} = await import('./requestTransport');
const { installSecureChannelRuntime } = await import('./runtime');
const { forgetStrictRefusals } = await import('./strictMode');
const { STRICT_REQUIRED_DETAIL } = await import('./refusals');
const { Purpose } = await import('./secureChannel');

const USER = 'user-1';
const AGENT = 'agent-1';
const CALL = 'https://app.test/proxy/agent-1/api/sessions';

let store: InstanceType<typeof SecureChannelKeyStore>;
let sockets: FakeSocket[];
let fetched: Request[];

beforeEach(() => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  vi.stubGlobal('window', { location: { origin: 'https://app.test' } });
  fetched = [];
  vi.stubGlobal('fetch', (request: Request) => {
    fetched.push(request);
    return Promise.resolve(new Response('"from the proxy route"', { status: 200 }));
  });
  connect.requests.length = 0;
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
  forgetStrictRefusals(null);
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
});
