// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { fakePageSignal } from '../realtime/__testing__/fakeEventTarget';
import { fakeScheduler, settle } from '../realtime/__testing__/fakeSocket';
import { CONNECT_TIMEOUT_MS } from '../realtime/webSocketChannel';
import {
  AGENT_OFFLINE_DETAIL,
  AGENT_TIMEOUT_DETAIL,
  AgentRequestChannel,
  DEVICE_REMOVED_DETAIL,
  REQUEST_TIMEOUT_MS,
  RequestChannelUnreachableError,
  type RequestSocket,
  type RequestSocketHooks,
  type RequestSocketResult,
} from './requestChannel';
import { KEY_NOT_PROVED_DETAIL } from './refusals';

const IDLE_CLOSE_MS = 60_000;

/** The secure socket of a `requests` connection; the test plays the agent. */
class FakeRequestSocket implements RequestSocket {
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number; reason: string }) => void) | null = null;
  readonly sent: Record<string, unknown>[] = [];
  closed = false;
  failedRecords = 0;

  send(data: string): void {
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }

  close(): void {
    this.closed = true;
  }

  failRecord(): void {
    this.failedRecords += 1;
  }

  respond(response: unknown): void {
    this.onmessage?.({ data: JSON.stringify(response) });
  }

  drop(code = 1006): void {
    this.onclose?.({ code, reason: '' });
  }
}

function harness(openSocket?: () => Promise<RequestSocketResult>) {
  const sockets: FakeRequestSocket[] = [];
  const hooks: RequestSocketHooks[] = [];
  const connectFailures: { code: number; transportOpened: boolean }[] = [];
  const timers = fakeScheduler();
  const page = fakePageSignal();
  const clock = { now: 0 };
  let ids = 0;
  const channel = new AgentRequestChannel({
    openSocket: (socketHooks) => {
      hooks.push(socketHooks);
      if (openSocket !== undefined) return openSocket();
      const socket = new FakeRequestSocket();
      sockets.push(socket);
      return Promise.resolve({ kind: 'socket', socket });
    },
    onConnectFailed: (code, _reason, transportOpened) => {
      connectFailures.push({ code, transportOpened });
    },
    now: () => clock.now,
    scheduler: timers.scheduler,
    pageHide: page.signal,
    newRequestId: () => {
      ids += 1;
      return `id-${String(ids)}`;
    },
  });

  /** The relay accepted the token and the agent answered the open request with ok. */
  async function open(): Promise<FakeRequestSocket> {
    await settle();
    const socket = sockets.at(-1);
    const socketHooks = hooks.at(-1);
    if (socket === undefined || socketHooks === undefined) throw new Error('no connection started');
    socketHooks.onTransportOpen();
    socket.onopen?.();
    await settle();
    return socket;
  }

  function fire(delayMs: number): void {
    const entry = timers.pending.find((candidate) => candidate.delayMs === delayMs);
    if (entry === undefined) throw new Error(`no timer of ${String(delayMs)} ms`);
    timers.pending.splice(timers.pending.indexOf(entry), 1);
    entry.fn();
  }

  return { channel, sockets, hooks, connectFailures, clock, timers, page, open, fire };
}

const GET_SESSIONS = { method: 'GET', path: '/api/sessions' } as const;

describe('AgentRequestChannel', () => {
  it('sends each call with its own ID on one connection and gives each its response', async () => {
    const h = harness();
    const list = h.channel.request(GET_SESSIONS);
    const create = h.channel.request({
      method: 'post',
      path: '/api/sessions',
      query: { dry: '1' },
      body: { kind: 'claude' },
    });
    const socket = await h.open();

    expect(h.sockets).toHaveLength(1);
    expect(socket.sent).toEqual([
      { request_id: 'id-1', method: 'GET', path: '/api/sessions' },
      {
        request_id: 'id-2',
        method: 'POST',
        path: '/api/sessions',
        query: { dry: '1' },
        body: { kind: 'claude' },
      },
    ]);
    socket.respond({ request_id: 'someone-else', status: 500 });
    socket.respond({ request_id: 'id-2', status: 201, body: { session_id: 's1' } });
    socket.respond({ request_id: 'id-1', status: 200, body: [] });

    expect(await create).toEqual({ status: 201, body: { session_id: 's1' } });
    expect(await list).toEqual({ status: 200, body: [] });
  });

  it.each([
    'not json',
    '[1,2]',
    'null',
    '{"status":200}',
    '{"request_id":1,"status":200}',
    '{"request_id":"id-1"}',
    '{"request_id":"id-1","status":"200"}',
    '{"request_id":"id-1","status":200.5}',
  ])('closes the connection with 4021 for the message %s, which is no response', async (message) => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    const socket = await h.open();

    socket.onmessage?.({ data: message });

    expect(socket.failedRecords).toBe(1);
    // The message answered no call.
    socket.respond({ request_id: 'id-1', status: 200, body: ['fresh'] });
    expect(await pending).toEqual({ status: 200, body: ['fresh'] });
  });

  it('answers 504 when the agent sends no response in time', async () => {
    const h = harness();
    const pending = h.channel.request({ method: 'POST', path: '/api/sessions' });
    const socket = await h.open();

    h.fire(REQUEST_TIMEOUT_MS);

    expect(await pending).toEqual({ status: 504, body: { detail: AGENT_TIMEOUT_DETAIL } });
    socket.respond({ request_id: 'id-1', status: 201 });
  });

  it('sends a GET again one time, with the same ID, when the connection closed under it', async () => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    const first = await h.open();

    first.drop();
    const second = await h.open();
    second.respond({ request_id: 'id-1', status: 200, body: ['fresh'] });

    expect(second).not.toBe(first);
    expect(second.sent).toEqual([{ request_id: 'id-1', method: 'GET', path: '/api/sessions' }]);
    expect(await pending).toEqual({ status: 200, body: ['fresh'] });
  });

  it('reads again with a new ID when the repeat of a GET already ran', async () => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    (await h.open()).drop();
    const second = await h.open();

    second.respond({ request_id: 'id-1', status: 409, body: { detail: 'duplicate_request' } });
    await settle();
    second.respond({ request_id: 'id-2', status: 200, body: ['fresh'] });

    expect(second.sent.map((message) => message.request_id)).toEqual(['id-1', 'id-2']);
    expect(await pending).toEqual({ status: 200, body: ['fresh'] });
  });

  it('gives up with 503 when the connection closes a second time under a GET', async () => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    (await h.open()).drop();
    (await h.open()).drop();

    expect(await pending).toEqual({ status: 503, body: { detail: AGENT_OFFLINE_DETAIL } });
    expect(h.sockets).toHaveLength(2);
  });

  it.each([
    { name: 'a call that changes something', request: { method: 'POST', path: '/api/sessions' } },
    { name: 'a GET whose caller chose the ID', request: { ...GET_SESSIONS, requestId: 'mine-1' } },
  ])('never sends $name again by itself', async ({ request }) => {
    const h = harness();
    const pending = h.channel.request(request);
    (await h.open()).drop();
    await settle();

    expect(await pending).toEqual({ status: 503, body: { detail: AGENT_OFFLINE_DETAIL } });
    expect(h.sockets).toHaveLength(1);
  });

  it('answers 409 for an ID that is still in flight and sends it one time', async () => {
    const h = harness();
    const first = h.channel.request({ ...GET_SESSIONS, requestId: 'mine-1' });
    const second = h.channel.request({ ...GET_SESSIONS, requestId: 'mine-1' });
    const socket = await h.open();

    expect(await second).toEqual({ status: 409, body: { detail: 'duplicate_request' } });
    expect(socket.sent).toHaveLength(1);
    socket.respond({ request_id: 'mine-1', status: 200, body: [] });
    expect((await first).status).toBe(200);
  });

  it('holds a device that the agent removed back from new connections for a time', async () => {
    const h = harness();
    const refused = h.channel.request(GET_SESSIONS);
    await settle();
    h.hooks[0]?.onTransportOpen();
    h.hooks[0]?.onOutcome({ kind: 'refused', error: 'device_not_enrolled' });
    h.sockets[0]?.drop(4022);

    expect(await refused).toEqual({ status: 503, body: { detail: DEVICE_REMOVED_DETAIL } });
    expect(await h.channel.request(GET_SESSIONS)).toEqual({
      status: 503,
      body: { detail: DEVICE_REMOVED_DETAIL },
    });
    expect(h.sockets).toHaveLength(1);

    h.clock.now = 30_000;
    void h.channel.request(GET_SESSIONS);
    await settle();
    expect(h.sockets).toHaveLength(2);
  });

  // The agent answered, so "offline" would be false. The state of the
  // computer says "key changed" when this lasts; the call only fails.
  it('answers 503 and does not call the agent offline when the handshake failed', async () => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    await settle();
    h.hooks[0]?.onTransportOpen();
    h.hooks[0]?.onOutcome({ kind: 'handshakeFailed' });
    h.sockets[0]?.drop(4020);

    expect(await pending).toEqual({ status: 503, body: { detail: KEY_NOT_PROVED_DETAIL } });
    expect(h.sockets[0]?.sent).toEqual([]);
  });

  it('holds failed handshakes in a row back longer each time, until a connection opens', async () => {
    const h = harness();
    // A screen that polls every second; each new connection fails its handshake.
    async function pollEverySecond(seconds: number): Promise<void> {
      for (let second = 0; second < seconds; second += 1) {
        const before = h.sockets.length;
        const pending = h.channel.request(GET_SESSIONS);
        await settle();
        if (h.sockets.length > before) {
          h.hooks.at(-1)?.onTransportOpen();
          h.hooks.at(-1)?.onOutcome({ kind: 'handshakeFailed' });
          h.sockets.at(-1)?.drop(4020);
        }
        expect(await pending).toEqual({ status: 503, body: { detail: KEY_NOT_PROVED_DETAIL } });
        h.clock.now += 1_000;
      }
    }

    await pollEverySecond(120);
    // Opened at 0, 1, 3, 7, 15, 31, 61 and 91 s: 1 s, doubled after each failure, up to 30 s.
    expect(h.sockets).toHaveLength(8);

    h.clock.now += 1_000;
    const answered = h.channel.request(GET_SESSIONS);
    const socket = await h.open();
    socket.respond({ request_id: socket.sent[0]?.request_id, status: 200, body: [] });
    expect((await answered).status).toBe(200);
    socket.drop();
    await pollEverySecond(2);
    // The open connection started the count again: 1 s, not 30 s.
    expect(h.sockets).toHaveLength(11);
  });

  it('rejects as unreachable when the relay never accepted the connection', async () => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    await settle();

    h.sockets[0]?.drop(1006);

    await expect(pending).rejects.toBeInstanceOf(RequestChannelUnreachableError);
    expect(h.connectFailures).toEqual([{ code: 1006, transportOpened: false }]);
  });

  it('drops a connection the relay does not accept in time, so calls stop waiting on it', async () => {
    // A stalled TLS handshake or HTTP upgrade sends no event at all; Chrome
    // waits 240 s before it gives up on its own.
    const h = harness();
    const first = h.channel.request(GET_SESSIONS);
    await settle();
    const joined = h.channel.request(GET_SESSIONS);
    await settle();
    const stalled = h.sockets[0];
    if (stalled === undefined) throw new Error('no socket was created');

    // Every timer here is 30 s, so they fire in the order they were armed:
    // the first call's own timeout, then the connect deadline.
    h.timers.runNext();
    expect(h.timers.runNext()).toBe(CONNECT_TIMEOUT_MS);

    expect(await first).toEqual({ status: 504, body: { detail: AGENT_TIMEOUT_DETAIL } });
    await expect(joined).rejects.toBeInstanceOf(RequestChannelUnreachableError);
    expect(stalled.closed).toBe(true);
    expect(h.connectFailures).toEqual([{ code: 1006, transportOpened: false }]);

    // The stalled socket answering after all counts nothing a second time.
    stalled.onopen?.();
    stalled.drop(1006);
    expect(h.connectFailures).toHaveLength(1);

    void h.channel.request(GET_SESSIONS);
    await settle();
    expect(h.sockets).toHaveLength(2);
  });

  it('drops a connection the relay has not accepted on pagehide, and keeps an accepted one', async () => {
    // A page in the back/forward cache runs no timers, so the pending upgrade
    // would hold up every socket of the next page in the tab for 240 s.
    const h = harness();
    const waiting = h.channel.request(GET_SESSIONS);
    await settle();
    const stalled = h.sockets[0];
    if (stalled === undefined) throw new Error('no socket was created');

    h.page.fire();

    await expect(waiting).rejects.toBeInstanceOf(RequestChannelUnreachableError);
    expect(stalled.closed).toBe(true);
    expect(h.connectFailures).toEqual([{ code: 1006, transportOpened: false }]);
    expect(h.timers.pending).toEqual([]);

    // The handshake after the relay accepted has its own timers, and Chrome
    // closes an open socket itself when it caches the page.
    const next = h.channel.request(GET_SESSIONS);
    await settle();
    const accepted = h.sockets[1];
    if (accepted === undefined) throw new Error('no second socket was created');
    h.hooks[1]?.onTransportOpen();
    h.page.fire();

    expect(accepted.closed).toBe(false);
    expect(h.connectFailures).toHaveLength(1);
    accepted.onopen?.();
    await settle();
    expect(accepted.sent).toEqual([{ request_id: 'id-2', method: 'GET', path: '/api/sessions' }]);
    accepted.respond({ request_id: 'id-2', status: 200, body: [] });
    expect(await next).toEqual({ status: 200, body: [] });
  });

  it('lets the handshake run past the connect deadline once the relay accepted the socket', async () => {
    // The handshake has its own timers; the deadline only covers what a
    // browser cannot bound itself.
    const h = harness();
    void h.channel.request(GET_SESSIONS);
    await settle();
    const socket = h.sockets[0];
    if (socket === undefined) throw new Error('no socket was created');

    h.hooks[0]?.onTransportOpen();
    while (h.timers.pending.length > 0) h.timers.runNext();

    expect(socket.closed).toBe(false);
    expect(h.connectFailures).toEqual([]);
    socket.onopen?.();
    void h.channel.request(GET_SESSIONS);
    await settle();
    expect(h.sockets).toHaveLength(1);
    expect(socket.sent).toEqual([{ request_id: 'id-2', method: 'GET', path: '/api/sessions' }]);
  });

  it('rejects as unreachable when no socket could be made', async () => {
    const h = harness(() => Promise.reject(new Error('no network')));

    await expect(h.channel.request(GET_SESSIONS)).rejects.toBeInstanceOf(
      RequestChannelUnreachableError,
    );
  });

  it('answers 503 and sends nothing when the agent closed before the open result', async () => {
    const h = harness();
    const pending = h.channel.request(GET_SESSIONS);
    await settle();
    h.hooks[0]?.onTransportOpen();

    h.sockets[0]?.drop(4012);

    expect(await pending).toEqual({ status: 503, body: { detail: AGENT_OFFLINE_DETAIL } });
    expect(h.sockets[0]?.sent).toEqual([]);
    expect(h.connectFailures).toEqual([{ code: 4012, transportOpened: true }]);
  });

  it('answers 503 with the reason when the keys of this device cannot be used', async () => {
    const h = harness(() => Promise.resolve({ kind: 'unavailable', detail: 'Cannot read the keys' }));

    expect(await h.channel.request({ method: 'POST', path: '/api/sessions' })).toEqual({
      status: 503,
      body: { detail: 'Cannot read the keys' },
    });
  });

  it('rejects with AbortError when the caller aborts', async () => {
    const h = harness();
    const controller = new AbortController();
    const pending = h.channel.request({ ...GET_SESSIONS, signal: controller.signal });
    const socket = await h.open();

    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    socket.respond({ request_id: 'id-1', status: 200, body: [] });
  });

  it('refuses a method and a request ID that the contract does not allow', async () => {
    const h = harness();

    expect(await h.channel.request({ method: 'TRACE', path: '/api/sessions' })).toEqual({
      status: 405,
      body: { detail: 'Method Not Allowed' },
    });
    await expect(
      h.channel.request({ ...GET_SESSIONS, requestId: 'has space' }),
    ).rejects.toBeInstanceOf(RangeError);
    expect(h.sockets).toHaveLength(0);
  });

  it('closes a quiet connection and opens a new one for the next call', async () => {
    const h = harness();
    const first = h.channel.request(GET_SESSIONS);
    const socket = await h.open();
    socket.respond({ request_id: 'id-1', status: 200, body: [] });
    await first;

    h.fire(IDLE_CLOSE_MS);
    expect(socket.closed).toBe(true);

    const second = h.channel.request(GET_SESSIONS);
    const next = await h.open();
    next.respond({ request_id: 'id-2', status: 200, body: [] });
    expect((await second).status).toBe(200);
    expect(next).not.toBe(socket);
  });

  it('does not use a connection that was still opening when the channel was reset', async () => {
    const h = harness();
    const pending = h.channel.request({ method: 'POST', path: '/api/sessions' });
    await settle();

    h.channel.reset();
    h.hooks[0]?.onTransportOpen();
    h.sockets[0]?.onopen?.();

    expect(await pending).toEqual({ status: 503, body: { detail: AGENT_OFFLINE_DETAIL } });
    expect(h.sockets[0]?.closed).toBe(true);
    expect(h.sockets[0]?.sent).toEqual([]);
  });

  // The connection that carries an approval ticket: `open()` sends no request.
  it('gives up an open with no request after 30 seconds and leaves the attempt to the next caller', async () => {
    const h = harness();
    const first = h.channel.open();
    await settle();
    // Past the transport open, so the connect deadline is not what ends it.
    h.hooks[0]?.onTransportOpen();

    h.fire(REQUEST_TIMEOUT_MS);
    expect(await first).toBe(false);

    // The attempt still runs: a later caller waits its own 30 seconds, not forever.
    const second = h.channel.open();
    h.fire(REQUEST_TIMEOUT_MS);
    expect(await second).toBe(false);

    const pending = h.channel.request(GET_SESSIONS);
    const socket = await h.open();
    socket.respond({ request_id: 'id-1', status: 200, body: [] });

    expect((await pending).status).toBe(200);
    expect(h.sockets).toHaveLength(1);
    expect(socket.closed).toBe(false);
  });

  it.each([
    { name: 'opened', opened: true },
    { name: 'closed before the open result', opened: false },
  ])('ends an open with no request and its 30 second timer when the connection $name', async ({ opened }) => {
    const h = harness();
    const result = h.channel.open();

    if (opened) {
      await h.open();
    } else {
      await settle();
      h.hooks[0]?.onTransportOpen();
      h.sockets[0]?.drop(4012);
    }

    expect(await result).toBe(opened);
    // Only the quiet-time close of the open connection is left.
    expect(h.timers.pending.map((timer) => timer.delayMs)).toEqual(opened ? [IDLE_CLOSE_MS] : []);
  });

  it('answers 503 for every call after it was disposed', async () => {
    const h = harness();
    h.channel.dispose();

    expect(await h.channel.request({ method: 'POST', path: '/api/sessions' })).toEqual({
      status: 503,
      body: { detail: AGENT_OFFLINE_DETAIL },
    });
    expect(h.sockets).toHaveLength(0);
  });
});
