// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fakeEventTarget, type FakeEventTarget } from '../realtime/__testing__/fakeEventTarget';
import { FakeSocket, fakeScheduler, settle } from '../realtime/__testing__/fakeSocket';
import { CONNECT_TIMEOUT_MS } from '../realtime/webSocketChannel';
import type { SecureSocketRequest } from './secureConnect';

/**
 * The enrolment on a real key store. The secure connection itself is a fake:
 * the test plays what the agent answered inside the channel.
 */
interface FakeSecureSocket {
  onopen: (() => void) | null;
  onclose: ((event: { code: number; reason: string }) => void) | null;
  closed: boolean;
  close(): void;
}

const connect = vi.hoisted(
  (): { token: string | null; requests: unknown[]; sockets: unknown[] } => ({
    token: 'agent-token',
    requests: [],
    sockets: [],
  }),
);

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve(connect.token),
}));

vi.mock('./secureConnect', () => ({
  wrapSecureSocket: (request: unknown) => {
    const socket = {
      onopen: null,
      onclose: null,
      closed: false,
      close() {
        this.closed = true;
      },
    };
    connect.requests.push(request);
    connect.sockets.push(socket);
    return socket;
  },
}));

const { enrolDevice } = await import('./enrol');
const { keyFingerprint, bytesToHex } = await import('./keyFingerprint');
const { SecureChannelKeyStore } = await import('./keyStore');
const { generateKeyPair } = await import('./noiseIk');
const { activateAccount, installSecureChannelRuntime, resolveAgentSecurity } = await import(
  './runtime'
);
const { Purpose } = await import('./secureChannel');

const USER = 'user-1';
const AGENT = 'agent-1';
const SECRET = 'b2'.repeat(32);

let store: InstanceType<typeof SecureChannelKeyStore>;
let urls: string[];
let confirmations: [string, string][];
let timers: ReturnType<typeof fakeScheduler>;
let win: FakeEventTarget;

beforeEach(() => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  win = fakeEventTarget();
  vi.stubGlobal('window', { ...win, location: { origin: 'https://app.test' } });
  connect.token = 'agent-token';
  connect.requests.length = 0;
  connect.sockets.length = 0;
  urls = [];
  confirmations = [];
  timers = fakeScheduler();
  store = new SecureChannelKeyStore(new IDBFactory());
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => USER,
    x25519Supported: () => Promise.resolve(true),
  });
  // Sign-in makes the device key. The enrolment only reads it.
  activateAccount(USER);
});

afterEach(() => {
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
});

const newKey = async (): Promise<Uint8Array<ArrayBuffer>> => (await generateKeyPair()).publicKey;

function enrol(agentKeyHex: string, replace = true) {
  return enrolDevice({
    agentId: AGENT,
    agentKey: agentKeyHex,
    pairingSecret: SECRET,
    confirmReplace: (pinned, next) => {
      confirmations.push([pinned, next]);
      return Promise.resolve(replace);
    },
    socketFactory: (url) => {
      urls.push(url);
      return new FakeSocket(url);
    },
    scheduler: timers.scheduler,
  });
}

async function connection(): Promise<{ socket: FakeSecureSocket; request: SecureSocketRequest }> {
  await vi.waitFor(() => expect(connect.sockets).toHaveLength(1), { interval: 2 });
  return {
    socket: connect.sockets[0] as FakeSecureSocket,
    request: connect.requests[0] as SecureSocketRequest,
  };
}

describe('enrolDevice', () => {
  it('pins the agent key only after the open result ok, and holds other connections until then', async () => {
    const key = await newKey();
    const result = enrol(bytesToHex(key));
    const { socket, request } = await connection();
    let other: string | null = null;
    const otherConnection = resolveAgentSecurity(AGENT).then((security) => {
      other = security.mode;
    });
    await settle();

    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
    expect(other).toBeNull();
    expect(urls).toEqual(['wss://app.test/relay/ws/secure/agent-1/requests?token=agent-token']);
    expect(request.purpose).toBe(Purpose.requests);
    expect(request.pairingSecret).toBe(SECRET);
    expect(request.agentKey).toEqual(key);
    expect(request.deviceKey.publicKey).toEqual((await store.deviceKey(USER))?.publicKey);

    socket.onopen?.();

    expect(await result).toEqual({ kind: 'enrolled', fingerprint: await keyFingerprint(key) });
    expect(await store.pinnedAgentKey(USER, AGENT)).toEqual(key);
    expect(socket.closed).toBe(true);
    await otherConnection;
    expect(other).toBe('secure');
  });

  it.each([
    { name: 'the agent refused the secret', error: 'pairing_refused', reason: 'pairingRefused' },
    { name: 'the agent refused the open request', error: 'open_refused', reason: 'refused' },
    { name: 'the agent refuses browsers', error: 'browsers_refused', reason: 'browsersRefused' },
  ])('pins nothing when $name', async ({ error, reason }) => {
    const result = enrol(bytesToHex(await newKey()));
    const { socket, request } = await connection();

    request.onTransportOpen?.();
    request.onOutcome({ kind: 'handshakeDone' });
    request.onOutcome({ kind: 'refused', error });
    socket.onclose?.({ code: 1000, reason: error });

    expect(await result).toEqual({ kind: 'failed', reason });
    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'notEnrolled' });
  });

  it('pins nothing when nobody proved the key of the code', async () => {
    const result = enrol(bytesToHex(await newKey()));
    const { socket, request } = await connection();

    request.onTransportOpen?.();
    request.onOutcome({ kind: 'handshakeFailed' });
    socket.onclose?.({ code: 4020, reason: '' });

    expect(await result).toEqual({ kind: 'failed', reason: 'handshakeFailed' });
    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
  });

  it.each([
    { code: 4028, opened: true, reason: 'agentTooOld' },
    { code: 4012, opened: true, reason: 'agentOffline' },
    { code: 1006, opened: true, reason: 'agentOffline' },
    { code: 1006, opened: false, reason: 'unreachable' },
    // A close code alone is never a refusal of the secret.
    { code: 4023, opened: true, reason: 'agentOffline' },
  ])('reports $reason for a close with $code and pins nothing', async ({ code, opened, reason }) => {
    const result = enrol(bytesToHex(await newKey()));
    const { socket, request } = await connection();

    if (opened) request.onTransportOpen?.();
    socket.onclose?.({ code, reason: '' });

    expect(await result).toEqual({ kind: 'failed', reason });
    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
  });

  it('gives up as unreachable when the relay does not accept the connection in time', async () => {
    // Without the deadline a stalled TLS handshake or HTTP upgrade keeps the
    // pairing screen waiting 240 s in Chrome.
    const result = enrol(bytesToHex(await newKey()));
    const { socket } = await connection();

    expect(timers.runNext()).toBe(CONNECT_TIMEOUT_MS);

    expect(await result).toEqual({ kind: 'failed', reason: 'unreachable' });
    expect(socket.closed).toBe(true);
    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
  });

  it('gives up as unreachable on pagehide before the relay accepted the connection', async () => {
    // A page in the back/forward cache runs no timers, so the pending upgrade
    // would hold up every socket of the next page in the tab.
    const result = enrol(bytesToHex(await newKey()));
    const { socket } = await connection();

    win.fire('pagehide');

    expect(await result).toEqual({ kind: 'failed', reason: 'unreachable' });
    expect(socket.closed).toBe(true);
    expect(timers.pending).toEqual([]);
    expect(win.count('pagehide')).toBe(0);
    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
  });

  it('keeps a different pinned key and opens no connection when the user says no', async () => {
    const pinned = await newKey();
    const next = await newKey();
    await store.pinAgentKey(USER, AGENT, pinned);

    const result = await enrol(bytesToHex(next), false);

    expect(result).toEqual({ kind: 'cancelled' });
    expect(confirmations).toEqual([[await keyFingerprint(pinned), await keyFingerprint(next)]]);
    expect(connect.sockets).toHaveLength(0);
    expect(await store.pinnedAgentKey(USER, AGENT)).toEqual(pinned);
  });

  it('replaces a different pinned key only after the new key was proved', async () => {
    const pinned = await newKey();
    const next = await newKey();
    await store.pinAgentKey(USER, AGENT, pinned);

    const failed = enrol(bytesToHex(next));
    const first = await connection();
    first.request.onOutcome({ kind: 'handshakeFailed' });
    first.socket.onclose?.({ code: 4020, reason: '' });
    expect((await failed).kind).toBe('failed');
    expect(await store.pinnedAgentKey(USER, AGENT)).toEqual(pinned);

    connect.sockets.length = 0;
    connect.requests.length = 0;
    const replaced = enrol(bytesToHex(next));
    (await connection()).socket.onopen?.();
    expect((await replaced).kind).toBe('enrolled');
    expect(await store.pinnedAgentKey(USER, AGENT)).toEqual(next);
  });

  it('asks nothing when the code carries the key that is pinned already', async () => {
    const key = await newKey();
    await store.pinAgentKey(USER, AGENT, key);

    const result = enrol(bytesToHex(key));
    (await connection()).socket.onopen?.();

    expect((await result).kind).toBe('enrolled');
    expect(confirmations).toEqual([]);
  });

  it('opens no connection for a key that is not 32 bytes of lowercase hex, or without a token', async () => {
    expect(await enrol('A1'.repeat(32))).toEqual({ kind: 'failed', reason: 'handshakeFailed' });
    connect.token = null;
    expect(await enrol(bytesToHex(await newKey()))).toEqual({ kind: 'failed', reason: 'noToken' });

    expect(connect.sockets).toHaveLength(0);
    expect(await store.pinnedAgentKey(USER, AGENT)).toBeNull();
  });
});
