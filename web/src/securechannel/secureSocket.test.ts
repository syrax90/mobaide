// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { bytesToHex, hexToBytes, readFixture } from '../protocol/__fixtures__/load';
import { FakeSocket, fakeScheduler } from '../realtime/__testing__/fakeSocket';
import { InitiatorHandshake, type Bytes, type X25519KeyPair } from './noiseIk';

/**
 * The connection runs the real handshake and the real record ciphers. Its
 * ephemeral key is the one of `secure_channel/handshake.json`, so the second
 * handshake message of that file answers it, and the test holds the agent's
 * side of the channel.
 */
const fixed = vi.hoisted((): { ephemeral: unknown } => ({ ephemeral: undefined }));

vi.mock('./secureChannel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./secureChannel')>();
  class FixtureEphemeralHandshake extends actual.DeviceHandshake {
    constructor(options: import('./secureChannel').DeviceHandshakeOptions) {
      super({ ...options, ephemeral: fixed.ephemeral as X25519KeyPair | undefined });
    }
  }
  return { ...actual, DeviceHandshake: FixtureEphemeralHandshake };
});

const { MAX_FRAGMENT_BODY_LEN, MAX_MESSAGE_LEN, SecureChannel, buildPrologue, encodeDeviceHello } =
  await import('./secureChannel');
const {
  FLOW_ACK_STEP_BYTES,
  FLOW_WINDOW_BYTES,
  HANDSHAKE_TIMEOUT_MS,
  OPEN_RESULT_TIMEOUT_MS,
  PING_INTERVAL_MS,
  SecureSocket,
  UNCONFIRMED_RECORD_LIMIT_MS,
} = await import('./secureSocket');
type SecureSocketOptions = import('./secureSocket').SecureSocketOptions;
type SecureSocketOutcome = import('./secureSocket').SecureSocketOutcome;
type Purpose = import('./secureChannel').Purpose;
type DeviceHello = import('./secureChannel').DeviceHello;

interface HandshakeCase {
  name: string;
  purpose: number;
  agent_id: string;
  session_id: string;
  device_hello: DeviceHello;
  message_1_hex: string;
  message_2_hex: string;
}

const handshakeFile = readFixture<{
  keys: Record<string, string>;
  handshakes: HandshakeCase[];
}>('secure_channel/handshake.json');

const DEVICE_ID = '0f8fad5b-d9cb-469f-a165-70867728950e';
const LIVENESS_TICK_MS = 5_000;
/** The fixed DER header of an X25519 private key in PKCS #8; the 32 key bytes follow. */
const PKCS8_X25519_PREFIX = '302e020100300506032b656e04220420';

const bytes = (hex: string): Bytes => new Uint8Array(hexToBytes(hex));
const text = (value: string): Bytes => new TextEncoder().encode(value);
const json = (data: Uint8Array): unknown => JSON.parse(new TextDecoder().decode(data));

async function fixtureKey(name: string): Promise<X25519KeyPair> {
  const der = bytes(PKCS8_X25519_PREFIX + (handshakeFile.keys[`${name}_private_hex`] ?? ''));
  const algorithm = { name: 'X25519' };
  return {
    privateKey: await crypto.subtle.importKey('pkcs8', der, algorithm, false, ['deriveBits']),
    publicKey: bytes(handshakeFile.keys[`${name}_public_hex`] ?? ''),
  };
}

function caseNamed(name: string): HandshakeCase {
  const found = handshakeFile.handshakes.find((testCase) => testCase.name === name);
  if (found === undefined) throw new Error(`no handshake vector ${name}`);
  return found;
}

const until = (check: () => void): Promise<void> => vi.waitFor(check, { interval: 2 });

async function harness(
  over: Partial<SecureSocketOptions> = {},
  caseName = 'requests_at_pairing',
) {
  const testCase = caseNamed(caseName);
  const agentPublicKey = bytes(handshakeFile.keys.agent_static_public_hex ?? '');
  const deviceKey = await fixtureKey('device_static');
  const prologue = buildPrologue(testCase.purpose as Purpose, testCase.agent_id, testCase.session_id);
  fixed.ephemeral = await fixtureKey('device_ephemeral');

  // The same handshake a second time gives the same two keys; the agent sends
  // with the key that the device receives with.
  const twin = new InitiatorHandshake({
    staticKey: deviceKey,
    remoteStatic: agentPublicKey,
    prologue,
    ephemeral: await fixtureKey('device_ephemeral'),
  });
  await twin.writeMessage1(encodeDeviceHello(testCase.device_hello));
  await twin.readMessage2(bytes(testCase.message_2_hex));
  const ciphers = twin.transportCiphers();
  const agent = new SecureChannel(ciphers.receive, ciphers.send, ciphers.handshakeHash);

  const raw = new FakeSocket('wss://relay.test/relay/ws/secure/a/requests?token=t');
  const timers = fakeScheduler();
  const clock = { now: 0 };
  const outcomes: SecureSocketOutcome[] = [];
  const messages: unknown[] = [];
  const closes: { code: number; reason: string }[] = [];
  let opened = 0;
  const socket = new SecureSocket({
    raw,
    purpose: testCase.purpose as Purpose,
    agentId: testCase.agent_id,
    ...(testCase.session_id === '' ? {} : { sessionId: testCase.session_id }),
    deviceKey,
    agentPublicKey,
    hello: testCase.device_hello,
    openRequest: { device_id: DEVICE_ID },
    messages: 'text',
    onOutcome: (outcome) => outcomes.push(outcome),
    now: () => clock.now,
    scheduler: timers.scheduler,
    visibility: () => () => undefined,
    ...over,
  });
  socket.onopen = () => {
    opened += 1;
  };
  socket.onmessage = (event) => messages.push(event.data);
  socket.onclose = (event) => closes.push(event);

  const sent = (index: number): Bytes => {
    const frame = raw.sent[index];
    if (!(frame instanceof Uint8Array)) throw new Error('the frame is not binary');
    return new Uint8Array(frame);
  };

  async function start(): Promise<void> {
    raw.accept();
    await until(() => expect(raw.sent).toHaveLength(1));
  }

  /** Up to the open request on the wire. */
  async function handshake(): Promise<void> {
    await start();
    raw.deliver(bytes(testCase.message_2_hex));
    await until(() => expect(raw.sent).toHaveLength(2));
  }

  async function fromAgent(message: string | Uint8Array): Promise<void> {
    const body = typeof message === 'string' ? text(message) : new Uint8Array(message);
    for (const record of await agent.seal(body)) raw.deliver(record);
  }

  async function open(): Promise<void> {
    await handshake();
    await fromAgent('{"ok":true}');
    await until(() => expect(opened).toBe(1));
  }

  function fire(delayMs: number): void {
    const entry = timers.pending.find((candidate) => candidate.delayMs === delayMs);
    if (entry === undefined) throw new Error(`no timer of ${String(delayMs)} ms`);
    timers.pending.splice(timers.pending.indexOf(entry), 1);
    entry.fn();
  }

  return {
    testCase, socket, raw, agent, clock, outcomes, messages, closes,
    opened: () => opened,
    sent, start, handshake, fromAgent, open, fire,
  };
}

describe('SecureSocket connection order', () => {
  it('opens only after the open result and then carries messages in both directions', async () => {
    const h = await harness();

    await h.start();
    expect(bytesToHex(h.sent(0))).toBe(h.testCase.message_1_hex);
    h.socket.send('{"too":"early"}');
    h.raw.deliver(bytes(h.testCase.message_2_hex));
    await until(() => expect(h.raw.sent).toHaveLength(2));
    expect(json((await h.agent.open(h.sent(1))) ?? new Uint8Array())).toEqual({
      device_id: DEVICE_ID,
    });
    expect(h.opened()).toBe(0);
    expect(h.socket.readyState).toBe(0);

    await h.fromAgent('{"ok":true}');
    await until(() => expect(h.opened()).toBe(1));
    h.socket.send('{"request_id":"r1"}');
    await h.fromAgent('{"request_id":"r1","status":200}');
    await until(() => expect(h.messages).toHaveLength(1));
    await until(() => expect(h.raw.sent).toHaveLength(3));

    expect(h.socket.readyState).toBe(1);
    expect(h.outcomes).toEqual([{ kind: 'handshakeDone' }, { kind: 'opened' }]);
    expect(json((await h.agent.open(h.sent(2))) ?? new Uint8Array())).toEqual({ request_id: 'r1' });
    expect(h.messages).toEqual(['{"request_id":"r1","status":200}']);
    expect(h.closes).toEqual([]);
  });

  it('sends the pairing secret inside the channel, in the open request only', async () => {
    const secret = 'b2'.repeat(32);
    const h = await harness({ openRequest: { device_id: DEVICE_ID, pairing_secret: secret } });

    await h.handshake();

    expect(json((await h.agent.open(h.sent(1))) ?? new Uint8Array())).toEqual({
      device_id: DEVICE_ID,
      pairing_secret: secret,
    });
    expect(new TextDecoder().decode(h.sent(0))).not.toContain(secret);
    expect(new TextDecoder().decode(h.sent(1))).not.toContain(secret);
  });

  it('gives session data as bytes and encrypts the bytes that it sends', async () => {
    const h = await harness({ messages: 'binary' }, 'session_io');
    await h.open();

    await h.fromAgent(new Uint8Array([0x6f, 0x00, 0xff]));
    h.socket.send(new Uint8Array([0x69, 0x41]));
    await until(() => expect(h.messages).toHaveLength(1));
    await until(() => expect(h.raw.sent).toHaveLength(3));

    expect(new Uint8Array(h.messages[0] as ArrayBuffer)).toEqual(new Uint8Array([0x6f, 0x00, 0xff]));
    await h.agent.open(h.sent(1));
    expect(await h.agent.open(h.sent(2))).toEqual(new Uint8Array([0x69, 0x41]));
  });
});

describe('SecureSocket refusals and faults', () => {
  it.each([
    { error: 'device_not_enrolled', code: 4022 },
    { error: 'pairing_refused', code: 4023 },
    { error: 'open_refused', code: 4024 },
    { error: 'something_new', code: 4024 },
  ])('closes with $code when the open result says $error', async ({ error, code }) => {
    const h = await harness();
    await h.handshake();

    await h.fromAgent(JSON.stringify({ ok: false, error }));
    await until(() => expect(h.closes).toHaveLength(1));

    expect(h.closes).toEqual([{ code, reason: error }]);
    expect(h.outcomes).toEqual([{ kind: 'handshakeDone' }, { kind: 'refused', error }]);
    expect(h.opened()).toBe(0);
    expect(h.raw.clientCloses).toEqual([1000]);
  });

  it('gives the reason of the open result approval_refused, and closes with 4023', async () => {
    const h = await harness({
      openRequest: { device_id: DEVICE_ID, approval_ticket: 'dGlja2V0LW9uZQ' },
    });
    await h.handshake();

    await h.fromAgent(
      JSON.stringify({ ok: false, error: 'approval_refused', reason: 'device_removed_later' }),
    );
    await until(() => expect(h.closes).toHaveLength(1));

    expect(h.closes).toEqual([{ code: 4023, reason: 'approval_refused' }]);
    expect(h.outcomes).toEqual([
      { kind: 'handshakeDone' },
      { kind: 'refused', error: 'approval_refused', reason: 'device_removed_later' },
    ]);
    expect(h.opened()).toBe(0);
  });

  it.each(['{"ok":1}', '{"error":"open_refused"}'])(
    'closes with 4021 for the open result %s, which has no boolean ok',
    async (result) => {
      const h = await harness();
      await h.handshake();

      await h.fromAgent(result);
      await until(() => expect(h.closes).toHaveLength(1));

      expect(h.closes[0]?.code).toBe(4021);
      expect(h.outcomes).toEqual([{ kind: 'handshakeDone' }]);
      expect(h.opened()).toBe(0);
      expect(h.raw.clientCloses).toEqual([4021]);
    },
  );

  it('fails the handshake when the answer does not prove the agent key', async () => {
    const h = await harness();
    await h.start();
    const answer = bytes(h.testCase.message_2_hex);
    answer[answer.length - 1] = (answer[answer.length - 1] ?? 0) ^ 1;

    h.raw.deliver(answer);
    await until(() => expect(h.closes).toHaveLength(1));

    expect(h.closes[0]?.code).toBe(4020);
    expect(h.outcomes).toEqual([{ kind: 'handshakeFailed' }]);
    expect(h.raw.sent).toHaveLength(1);
  });

  it('takes a refusal as a fact only from an open result, never from a close code', async () => {
    const h = await harness();
    await h.handshake();

    h.raw.serverClose(4022, 'secure_channel_device_not_enrolled');
    await until(() => expect(h.closes).toHaveLength(1));

    expect(h.closes).toEqual([{ code: 4022, reason: 'secure_channel_device_not_enrolled' }]);
    expect(h.outcomes).toEqual([{ kind: 'handshakeDone' }]);
  });

  it('closes with 4021 for a record that does not decrypt and gives nothing more', async () => {
    const h = await harness();
    await h.open();
    const [record] = await h.agent.seal(text('{"n":1}'));
    if (record === undefined) throw new Error('no record');
    record[record.length - 1] = (record[record.length - 1] ?? 0) ^ 1;

    h.raw.deliver(record);
    await until(() => expect(h.closes).toHaveLength(1));
    await h.fromAgent('{"n":2}');

    expect(h.closes[0]?.code).toBe(4021);
    expect(h.messages).toEqual([]);
    expect(h.raw.clientCloses).toEqual([4021]);
  });

  it('never takes a text frame of the relay as a message of the agent', async () => {
    const h = await harness();
    await h.open();

    h.raw.deliver('{"type":"sessions.changed","payload":{"sessions":[]}}');
    await h.fromAgent('{"n":1}');
    await until(() => expect(h.messages).toHaveLength(1));

    expect(h.messages).toEqual(['{"n":1}']);
    expect(h.closes).toEqual([]);
  });

  it('closes with 4021 for a text message that is not JSON, unless the consumer reads it itself', async () => {
    const checked = await harness();
    await checked.open();
    await checked.fromAgent('not json');
    await until(() => expect(checked.closes).toHaveLength(1));
    expect(checked.closes[0]?.code).toBe(4021);
    expect(checked.messages).toEqual([]);

    const unchecked = await harness({ validateJson: false });
    await unchecked.open();
    await unchecked.fromAgent('not json');
    await until(() => expect(unchecked.messages).toEqual(['not json']));
  });
});

describe('SecureSocket time limits', () => {
  it('closes with 4020 when the agent sends no second handshake message in time', async () => {
    const h = await harness();
    await h.start();

    h.clock.now = HANDSHAKE_TIMEOUT_MS;
    h.fire(HANDSHAKE_TIMEOUT_MS);

    expect(h.closes[0]?.code).toBe(4020);
    expect(h.outcomes).toEqual([{ kind: 'handshakeFailed' }]);
  });

  it('does not count a handshake timer that the browser held back against the agent key', async () => {
    const h = await harness();
    await h.start();

    h.clock.now = HANDSHAKE_TIMEOUT_MS + 60_000;
    h.fire(HANDSHAKE_TIMEOUT_MS);

    expect(h.closes[0]?.code).toBe(4020);
    expect(h.outcomes).toEqual([]);
  });

  it('closes with 4027 when no open result comes in time', async () => {
    const h = await harness();
    await h.handshake();

    h.clock.now = OPEN_RESULT_TIMEOUT_MS;
    h.fire(OPEN_RESULT_TIMEOUT_MS);

    expect(h.closes).toEqual([{ code: 4027, reason: 'secure_channel_timeout' }]);
    expect(h.outcomes).toEqual([{ kind: 'handshakeDone' }]);
    expect(h.opened()).toBe(0);
  });

  it('pings, stays open while the agent confirms, and closes with 4027 when it stops', async () => {
    const h = await harness();
    await h.open();

    h.clock.now = PING_INTERVAL_MS;
    h.fire(LIVENESS_TICK_MS);
    await until(() => expect(h.raw.sent).toHaveLength(3));
    await h.agent.open(h.sent(1));
    expect(await h.agent.open(h.sent(2))).toBeNull();
    h.raw.deliver(await h.agent.ping());
    // Records are read in order: once this message is here, the ping was read.
    await h.fromAgent('{"n":1}');
    await until(() => expect(h.messages).toHaveLength(1));

    // Every record so far is confirmed: the time since the first one is no fault.
    h.clock.now = PING_INTERVAL_MS + UNCONFIRMED_RECORD_LIMIT_MS;
    h.fire(LIVENESS_TICK_MS);
    await until(() => expect(h.raw.sent).toHaveLength(4));
    expect(h.closes).toEqual([]);

    h.clock.now += UNCONFIRMED_RECORD_LIMIT_MS;
    h.fire(LIVENESS_TICK_MS);
    expect(h.closes).toEqual([{ code: 4027, reason: 'secure_channel_timeout' }]);
  });

  it('refuses a record that arrives after its own records stayed unconfirmed too long', async () => {
    const h = await harness();
    await h.open();

    h.clock.now = UNCONFIRMED_RECORD_LIMIT_MS;
    await h.fromAgent('{"held":"back"}');
    await until(() => expect(h.closes).toHaveLength(1));

    expect(h.closes[0]?.code).toBe(4027);
    expect(h.messages).toEqual([]);
  });
});

/**
 * PROTOCOL.md "Secure channel flow control". Confirmations travel in pings, so
 * a receiver confirms after each 131,072 bytes and a sender keeps at most
 * 524,288 bytes unconfirmed. Without both, a large message on a slow link
 * stays unconfirmed past the 90-second limit and the connection closes.
 */
describe('SecureSocket flow control', () => {
  const FULL_RECORD = MAX_FRAGMENT_BODY_LEN + 17;
  const SOCKET_BUFFER_POLL_MS = 50;

  function pattern(length: number): Bytes {
    const data = new Uint8Array(length);
    for (let index = 0; index < length; index += 1) data[index] = index % 251;
    return data;
  }

  async function digest(data: Uint8Array): Promise<string> {
    return bytesToHex(new Uint8Array(await crypto.subtle.digest('SHA-256', new Uint8Array(data))));
  }

  /** Lets work that is already queued run. It proves nothing by itself; each test also checks the order on the wire. */
  const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));

  it('confirms at once when 131,072 bytes arrived since its last ping', async () => {
    const h = await harness({ messages: 'binary' }, 'session_io');
    await h.open();
    const body = pattern(3 * MAX_FRAGMENT_BODY_LEN);
    const [first, second, third] = await h.agent.seal(body);
    if (first === undefined || second === undefined || third === undefined) {
      throw new Error('the message does not have three records');
    }
    expect(first.length).toBe(FULL_RECORD);

    // The open result and two full records pass the step. No timer runs.
    h.raw.deliver(first);
    h.raw.deliver(second);
    await until(() => expect(h.raw.sent).toHaveLength(3));
    await h.agent.open(h.sent(1));
    expect(await h.agent.open(h.sent(2))).toBeNull();
    // The count says when the ping was made: after the second record, not the
    // first. It confirms the open result and both records.
    expect(h.agent.recordsAcked).toBe(3);

    // The ping started the count again: one more record is below the step.
    h.raw.deliver(third);
    await until(() => expect(h.messages).toHaveLength(1));
    expect(h.raw.sent).toHaveLength(3);
    expect(new Uint8Array(h.messages[0] as ArrayBuffer)).toEqual(body);
  });

  it('holds message records back at 524,288 unconfirmed bytes, still pings, and goes on after a confirmation', async () => {
    const h = await harness({ messages: 'binary' }, 'session_io');
    await h.open();
    const message = pattern(1_048_576);
    const records = Math.ceil(message.length / MAX_FRAGMENT_BODY_LEN);
    expect(records).toBe(17);

    h.socket.send(message);
    // The open request and eight full records fill the window.
    await until(() => expect(h.raw.sent).toHaveLength(2 + 8));
    await settle();
    expect(h.raw.sent).toHaveLength(10);
    expect(h.sent(1).length + 8 * FULL_RECORD).toBeGreaterThanOrEqual(FLOW_WINDOW_BYTES);

    // A ping is never held back: it goes out between two fragments.
    h.clock.now = PING_INTERVAL_MS;
    h.fire(LIVENESS_TICK_MS);
    await until(() => expect(h.raw.sent).toHaveLength(11));
    const opened: (Bytes | null)[] = [];
    for (let index = 1; index < 11; index += 1) opened.push(await h.agent.open(h.sent(index)));
    expect(opened.slice(1)).toEqual(Array.from({ length: 9 }, () => null));

    // The confirmation makes room: the other nine records follow.
    h.raw.deliver(await h.agent.ping());
    await until(() => expect(h.raw.sent).toHaveLength(11 + 9));
    let received: Bytes | null = null;
    for (let index = 11; index < 20; index += 1) received = await h.agent.open(h.sent(index));
    expect(await digest(received ?? new Uint8Array())).toBe(await digest(message));
    expect(h.closes).toEqual([]);
  });

  it('starts the 90-second clock of a record at its hand-over, and closes with 4027 when the peer stops confirming', async () => {
    const h = await harness({ messages: 'binary' }, 'session_io');
    await h.open();
    h.socket.send(pattern(1_048_576));
    await until(() => expect(h.raw.sent).toHaveLength(10));

    // The peer confirms late, but in time. The second half goes out only now.
    h.clock.now = 80_000;
    for (let index = 1; index < 10; index += 1) await h.agent.open(h.sent(index));
    h.raw.deliver(await h.agent.ping());
    // The 30-second ping of the device, which was due, and eight records. The
    // ping is unconfirmed too, so the last record waits again.
    await until(() => expect(h.raw.sent).toHaveLength(10 + 1 + 8));
    await settle();
    expect(h.raw.sent).toHaveLength(19);

    // The message was queued 100 seconds ago; its last records left 20 seconds ago.
    h.clock.now = 100_000;
    h.fire(LIVENESS_TICK_MS);
    expect(h.closes).toEqual([]);

    // Nobody confirms them: 90 seconds after the hand-over the connection closes.
    h.clock.now = 80_000 + UNCONFIRMED_RECORD_LIMIT_MS;
    h.fire(LIVENESS_TICK_MS);
    expect(h.closes).toEqual([{ code: 4027, reason: 'secure_channel_timeout' }]);
  });

  it('keeps the send buffer of the browser small, and does not hold a ping back for it', async () => {
    const h = await harness();
    await h.open();
    let buffered = 1_000_000;
    Object.defineProperty(h.raw, 'bufferedAmount', { get: () => buffered });

    h.socket.send('{"n":1}');
    await settle();
    expect(h.raw.sent).toHaveLength(2);
    h.fire(SOCKET_BUFFER_POLL_MS);
    await settle();
    expect(h.raw.sent).toHaveLength(2);

    h.clock.now = PING_INTERVAL_MS;
    h.fire(LIVENESS_TICK_MS);
    await until(() => expect(h.raw.sent).toHaveLength(3));
    await h.agent.open(h.sent(1));
    expect(await h.agent.open(h.sent(2))).toBeNull();

    buffered = 0;
    h.fire(SOCKET_BUFFER_POLL_MS);
    await until(() => expect(h.raw.sent).toHaveLength(4));
    expect(json((await h.agent.open(h.sent(3))) ?? new Uint8Array())).toEqual({ n: 1 });
  });

  it('refuses a message over 16 MiB before anything goes on the wire', async () => {
    const h = await harness({ messages: 'binary' }, 'session_io');
    await h.open();
    let errors = 0;
    h.socket.onerror = () => {
      errors += 1;
    };

    h.socket.send(new Uint8Array(MAX_MESSAGE_LEN + 1));
    h.socket.send(new Uint8Array([1]));
    await until(() => expect(h.raw.sent).toHaveLength(3));

    expect(errors).toBe(1);
    await h.agent.open(h.sent(1));
    expect(await h.agent.open(h.sent(2))).toEqual(new Uint8Array([1]));
  });

  /**
   * A link that delivers about 100 KiB each second, on a clock that the test
   * moves. 16 MiB take about 164 seconds, far over the 90-second limit, so the
   * transfer only works when both rules hold.
   */
  describe('a 16 MiB message over a link of 100 KiB per second', () => {
    const LINK_BYTES_PER_MS = 102.4;
    const MESSAGE_BYTES = 16 * 1024 * 1024;

    function virtualTime() {
      let now = 0;
      const timers: { at: number; fn: () => void }[] = [];
      return {
        now: () => now,
        scheduler: {
          schedule(fn: () => void, delayMs: number) {
            const entry = { at: now + delayMs, fn };
            timers.push(entry);
            return () => {
              const index = timers.indexOf(entry);
              if (index >= 0) timers.splice(index, 1);
            };
          },
        },
        /** Runs every timer that is due on the way, each at its own time. */
        advanceTo(time: number): void {
          for (;;) {
            timers.sort((a, b) => a.at - b.at);
            const next = timers[0];
            if (next === undefined || next.at > time) break;
            timers.shift();
            now = Math.max(now, next.at);
            next.fn();
          }
          now = Math.max(now, time);
        },
      };
    }

    it('goes from the device to the agent without a 4027 close', { timeout: 60_000 }, async () => {
      const time = virtualTime();
      const h = await harness(
        { messages: 'binary', now: time.now, scheduler: time.scheduler },
        'session_io',
      );
      await h.open();
      const message = pattern(MESSAGE_BYTES);
      h.socket.send(message);

      // The agent: it reads each record when the link delivers it, and it
      // confirms by the receiver rule and every 30 seconds.
      let read = 1;
      let confirmed = 0;
      let linkFreeAt = 0;
      let sinceAgentPing = 0;
      let agentPingAt = 0;
      let maxUnconfirmed = 0;
      let received: Bytes | null = null;
      const unconfirmedBytes = (): number => {
        let total = 0;
        for (let index = confirmed + 1; index < h.raw.sent.length; index += 1) {
          total += h.sent(index).length;
        }
        return total;
      };

      while (received === null) {
        // The device hands records over until its window is full.
        await until(() =>
          expect(h.raw.sent.length > read || unconfirmedBytes() >= FLOW_WINDOW_BYTES).toBe(true),
        );
        maxUnconfirmed = Math.max(maxUnconfirmed, unconfirmedBytes());
        expect(h.raw.sent.length).toBeGreaterThan(read);
        const record = h.sent(read);
        read += 1;
        linkFreeAt = Math.max(linkFreeAt, time.now()) + record.length / LINK_BYTES_PER_MS;
        time.advanceTo(linkFreeAt);
        const opened = await h.agent.open(record);
        if (opened !== null && read > 2) received = opened;
        sinceAgentPing += record.length;
        if (
          sinceAgentPing >= FLOW_ACK_STEP_BYTES ||
          time.now() - agentPingAt >= PING_INTERVAL_MS
        ) {
          sinceAgentPing = 0;
          agentPingAt = time.now();
          confirmed = read - 1;
          h.raw.deliver(await h.agent.ping());
        }
      }

      expect(await digest(received)).toBe(await digest(message));
      expect(h.closes).toEqual([]);
      expect(time.now()).toBeGreaterThan(UNCONFIRMED_RECORD_LIMIT_MS);
      // The window, the record that crossed it, and a ping or two.
      expect(maxUnconfirmed).toBeLessThan(FLOW_WINDOW_BYTES + 2 * FULL_RECORD);
    });

    it('comes from the agent to the device without a 4027 close', { timeout: 60_000 }, async () => {
      const time = virtualTime();
      const h = await harness(
        { messages: 'binary', now: time.now, scheduler: time.scheduler },
        'session_io',
      );
      await h.open();
      const message = pattern(MESSAGE_BYTES);
      const sealer = h.agent.sealByFragment(message);

      // The agent keeps the sender rule: it waits while its window is full.
      // Time moves only when the link delivers a record, so a device that
      // confirmed only on its 30-second timer would leave the agent waiting.
      const unconfirmed: { count: number; size: number }[] = [];
      let unconfirmedBytes = 0;
      let read = 1;
      let linkFreeAt = 0;
      let agentPingAt = 0;
      const sent = (record: Bytes): void => {
        unconfirmed.push({ count: h.agent.recordsSent, size: record.length });
        unconfirmedBytes += record.length;
        h.raw.deliver(record);
      };
      const readDeviceRecords = async (): Promise<void> => {
        while (read < h.raw.sent.length) {
          await h.agent.open(h.sent(read));
          read += 1;
        }
        while (unconfirmed[0] !== undefined && unconfirmed[0].count <= h.agent.recordsAcked) {
          unconfirmedBytes -= unconfirmed[0].size;
          unconfirmed.shift();
        }
      };

      while (sealer.remaining > 0) {
        await readDeviceRecords();
        // The 30-second ping of the agent confirms the pings of the device.
        if (time.now() - agentPingAt >= PING_INTERVAL_MS) {
          agentPingAt = time.now();
          sent(await h.agent.ping());
        }
        if (unconfirmedBytes >= FLOW_WINDOW_BYTES) {
          const seen = read;
          await until(() => {
            expect(h.closes).toEqual([]);
            expect(h.raw.sent.length).toBeGreaterThan(seen);
          });
          continue;
        }
        const record = await sealer.next();
        linkFreeAt = Math.max(linkFreeAt, time.now()) + record.length / LINK_BYTES_PER_MS;
        time.advanceTo(linkFreeAt);
        sent(record);
      }

      await until(() => expect(h.messages).toHaveLength(1));
      expect(await digest(new Uint8Array(h.messages[0] as ArrayBuffer))).toBe(await digest(message));
      expect(h.closes).toEqual([]);
      expect(time.now()).toBeGreaterThan(UNCONFIRMED_RECORD_LIMIT_MS);
      // After the open request, the device sent only pings: one for each step.
      await readDeviceRecords();
      expect(read - 2).toBeGreaterThan(MESSAGE_BYTES / (FLOW_ACK_STEP_BYTES + FULL_RECORD) - 1);
    });
  });
});
