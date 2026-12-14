/**
 * The Mobaide layer over the Noise handshake: prologue, device hello, records.
 *
 * PROTOCOL.md "proto-v8" is the contract. A check on data from the wire that
 * fails throws `NoiseError`, and the caller must close the connection. A value
 * from the caller that cannot be used throws `RangeError` or `TypeError`;
 * nothing went on the wire. `secureSocket.ts` adds the timers and the writer.
 */
import {
  CipherState,
  InitiatorHandshake,
  MAX_NOISE_MESSAGE_LEN,
  NoiseError,
  TAG_LEN,
  concatBytes,
  type Bytes,
  type X25519KeyPair,
} from './noiseIk';

export const CHANNEL_LABEL = 'MobaideSecureChannel';
export const CHANNEL_VERSION = 1;

export const MAX_RECORD_LEN = MAX_NOISE_MESSAGE_LEN;
export const MAX_FRAGMENT_BODY_LEN = MAX_RECORD_LEN - TAG_LEN - 1;
export const MAX_MESSAGE_LEN = 16 * 1024 * 1024;

const MAX_DEVICE_HELLO_LEN = 1024;
const MAX_DEVICE_NAME_CODE_POINTS = 100;
const MAX_ID_LEN = 255;
const FALLBACK_DEVICE_NAME = 'Unknown device';
const KIND_FINAL = 0x00;
const KIND_MORE = 0x01;
const KIND_PING = 0x02;
const PING_BODY_LEN = 8;
const NO_ASSOCIATED_DATA: Bytes = new Uint8Array(0);
// Control, format, surrogate, line separator, paragraph separator.
const FORBIDDEN_IN_A_NAME = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;
const ALL_FORBIDDEN_IN_A_NAME = new RegExp(FORBIDDEN_IN_A_NAME, 'gu');

/** What one connection carries. The first four values match the tunnel channels. */
export const Purpose = {
  sessionIo: 0x01,
  sessionsList: 0x02,
  events: 0x03,
  autoscan: 0x04,
  requests: 0x05,
} as const;

export type Purpose = (typeof Purpose)[keyof typeof Purpose];

/** The handshake prologue. Both sides build it from what they know themselves. */
export function buildPrologue(purpose: Purpose, agentId: string, sessionId = ''): Bytes {
  const encoder = new TextEncoder();
  const agent = encoder.encode(agentId);
  const session = encoder.encode(sessionId);
  if (agent.length < 1 || agent.length > MAX_ID_LEN) {
    throw new RangeError('agentId must have 1 to 255 bytes');
  }
  if (session.length > MAX_ID_LEN) {
    throw new RangeError('sessionId must have at most 255 bytes');
  }
  if ((purpose === Purpose.sessionIo) !== session.length > 0) {
    throw new RangeError('only a session connection has a sessionId');
  }
  return concatBytes(
    encoder.encode(CHANNEL_LABEL),
    Uint8Array.of(CHANNEL_VERSION, purpose, agent.length),
    agent,
    Uint8Array.of(session.length),
    session,
  );
}

/** The payload of the first handshake message. Make `name` with `cleanDeviceName`. */
export interface DeviceHello {
  name: string;
  platform: 'android' | 'ios' | 'web';
}

const trimSpaces = (text: string): string => text.replace(/^ +| +$/g, '');

/**
 * Make a device name that the agent accepts from any text. The agent shows the
 * name in a terminal and in prompts, so it must hold no control or format
 * character.
 */
export function cleanDeviceName(raw: string): string {
  const kept = trimSpaces(raw.replace(ALL_FORBIDDEN_IN_A_NAME, ''));
  const cut = trimSpaces([...kept].slice(0, MAX_DEVICE_NAME_CODE_POINTS).join(''));
  return cut === '' ? FALLBACK_DEVICE_NAME : cut;
}

/** The name rule of the device hello: 1 to 100 code points, none of the five categories. */
export function isValidDeviceName(name: string): boolean {
  const codePoints = [...name].length;
  return (
    codePoints >= 1 &&
    codePoints <= MAX_DEVICE_NAME_CODE_POINTS &&
    !FORBIDDEN_IN_A_NAME.test(name)
  );
}

export function encodeDeviceHello(hello: DeviceHello): Bytes {
  const codePoints = [...hello.name].length;
  if (codePoints < 1 || codePoints > MAX_DEVICE_NAME_CODE_POINTS) {
    throw new RangeError('device name must have 1 to 100 characters');
  }
  if (FORBIDDEN_IN_A_NAME.test(hello.name)) {
    throw new RangeError('device name holds a character that is not allowed');
  }
  const payload = new TextEncoder().encode(
    JSON.stringify({ name: hello.name, platform: hello.platform }),
  );
  if (payload.length > MAX_DEVICE_HELLO_LEN) {
    throw new RangeError('device hello is too long');
  }
  return payload;
}

/** Split one message into record plaintexts, each with its kind byte. */
export function fragmentMessage(message: Bytes): Bytes[] {
  if (message.length > MAX_MESSAGE_LEN) {
    throw new RangeError('message is too long');
  }
  const fragments: Bytes[] = [];
  let offset = 0;
  while (message.length - offset > MAX_FRAGMENT_BODY_LEN) {
    fragments.push(
      concatBytes(
        Uint8Array.of(KIND_MORE),
        message.subarray(offset, offset + MAX_FRAGMENT_BODY_LEN),
      ),
    );
    offset += MAX_FRAGMENT_BODY_LEN;
  }
  fragments.push(concatBytes(Uint8Array.of(KIND_FINAL), message.subarray(offset)));
  return fragments;
}

/** Joins record plaintexts back into messages. */
export class Reassembler {
  private readonly maxMessageLen: number;
  private parts: Bytes[] = [];
  private size = 0;

  constructor(maxMessageLen = MAX_MESSAGE_LEN) {
    this.maxMessageLen = maxMessageLen;
  }

  /** The message when `plaintext` completes one, else `null`. */
  feed(plaintext: Bytes): Bytes | null {
    const kind = plaintext[0];
    if (kind === undefined) {
      throw new NoiseError('record has no kind byte');
    }
    const body = plaintext.subarray(1);
    if (kind === KIND_MORE) {
      if (body.length !== MAX_FRAGMENT_BODY_LEN) {
        throw new NoiseError('fragment is not full');
      }
    } else if (kind === KIND_FINAL) {
      if (this.parts.length > 0 && body.length === 0) {
        throw new NoiseError('last fragment is empty');
      }
    } else {
      throw new NoiseError('unknown record kind');
    }
    if (this.size + body.length > this.maxMessageLen) {
      throw new NoiseError('message is too long');
    }
    this.parts.push(body);
    this.size += body.length;
    if (kind === KIND_MORE) {
      return null;
    }
    const message = concatBytes(...this.parts);
    this.parts = [];
    this.size = 0;
    return message;
  }
}

/**
 * One message that is sealed one record at a time (PROTOCOL.md "Secure
 * channel flow control"). The counter of a record is taken when `next` runs,
 * so a ping can take the counter between two fragments of a long message.
 */
export interface MessageSealer {
  /** How many records the message still needs. */
  readonly remaining: number;
  /**
   * Encrypt the next fragment. Put the record on the wire before the next
   * call of `next`, `seal` or `ping`: the receiver takes records in the order
   * of their counters. Only a ping may come between two fragments.
   */
  next(): Promise<Bytes>;
}

/**
 * The two record ciphers of one connection, after the handshake.
 *
 * WebCrypto is asynchronous, so each direction runs its calls one after the
 * other in call order: records keep the order of the `seal` and `ping` calls,
 * and `open` sees records in the order they were passed in. A record that
 * fails poisons the channel: every later call rejects.
 *
 * Put the records of one `seal` call on the wire together and in order. The
 * receiver refuses a record that arrives out of order. A ping is a record too:
 * send it through the same ordered writer.
 *
 * The channel holds no timer. The caller sends a ping on time and compares
 * `recordsAcked` with the time it sent each record (PROTOCOL.md "Secure channel
 * liveness"). For a long message, `sealByFragment` gives one record per step,
 * so the caller can hold a fragment back and still send a ping.
 */
export class SecureChannel {
  readonly handshakeHash: Bytes;
  private readonly send: CipherState;
  private readonly receive: CipherState;
  private readonly reassembler: Reassembler;
  private sendQueue: Promise<unknown> = Promise.resolve();
  private receiveQueue: Promise<unknown> = Promise.resolve();
  private sentFirst = false;
  private receivedFirst = false;
  private failed = false;
  private sent = 0;
  private received = 0;
  private acked = 0;

  constructor(
    send: CipherState,
    receive: CipherState,
    handshakeHash: Bytes,
    maxMessageLen = MAX_MESSAGE_LEN,
  ) {
    this.send = send;
    this.receive = receive;
    this.handshakeHash = handshakeHash;
    this.reassembler = new Reassembler(maxMessageLen);
  }

  /** How many records this side made. Record i is the i-th, from 0. */
  get recordsSent(): number {
    return this.sent;
  }

  /** The other side confirmed every record with a number below this value. */
  get recordsAcked(): number {
    return this.acked;
  }

  /** Encrypt one message into records. The first message of a connection must fit in one record. */
  seal(message: Bytes): Promise<Bytes[]> {
    const result = this.sendQueue.then(() => {
      const fragments = fragmentMessage(message);
      if (!this.sentFirst && fragments.length !== 1) {
        throw new RangeError('the first message must fit in one record');
      }
      this.sentFirst = true;
      return this.encrypt(fragments);
    });
    this.sendQueue = result.catch(() => undefined);
    return result;
  }

  /**
   * Start one message that goes out fragment by fragment. Nothing is
   * encrypted until `next` is called. The records are the same as those of
   * `seal` when no ping comes between them. A message over the limit throws
   * `RangeError` here; nothing went on the wire.
   */
  sealByFragment(message: Bytes): MessageSealer {
    if (message.length > MAX_MESSAGE_LEN) {
      throw new RangeError('message is too long');
    }
    // The last fragment is never empty after a "more" record, so a message of
    // exactly n full fragments has n records, and an empty message has one.
    const total = Math.max(1, Math.ceil(message.length / MAX_FRAGMENT_BODY_LEN));
    let index = 0;
    const next = (): Promise<Bytes> => {
      const result = this.sendQueue.then(async () => {
        if (index >= total) {
          throw new RangeError('the message is complete');
        }
        if (!this.sentFirst && total !== 1) {
          throw new RangeError('the first message must fit in one record');
        }
        this.sentFirst = true;
        const last = index === total - 1;
        const offset = index * MAX_FRAGMENT_BODY_LEN;
        const body = message.subarray(offset, last ? message.length : offset + MAX_FRAGMENT_BODY_LEN);
        index += 1;
        const records = await this.encrypt([
          concatBytes(Uint8Array.of(last ? KIND_FINAL : KIND_MORE), body),
        ]);
        return records[0] ?? NO_ASSOCIATED_DATA;
      });
      this.sendQueue = result.catch(() => undefined);
      return result;
    };
    return {
      get remaining() {
        return total - index;
      },
      next,
    };
  }

  /** A record with no message. It confirms the records received so far. */
  ping(): Promise<Bytes> {
    const result = this.sendQueue.then(async () => {
      if (!this.sentFirst) {
        throw new RangeError('a ping cannot be the first record');
      }
      const plaintext = new Uint8Array(1 + PING_BODY_LEN);
      plaintext[0] = KIND_PING;
      new DataView(plaintext.buffer).setBigUint64(1, BigInt(this.received));
      const records = await this.encrypt([plaintext]);
      return records[0] ?? NO_ASSOCIATED_DATA;
    });
    this.sendQueue = result.catch(() => undefined);
    return result;
  }

  /**
   * Decrypt the next record. The message it completes, else `null`. Pass a
   * `Uint8Array`: a WebSocket gives an `ArrayBuffer`, which must be wrapped.
   */
  open(record: Bytes): Promise<Bytes | null> {
    const result = this.receiveQueue.then(() =>
      this.poisoningOnFailure(async () => {
        if (
          !(record instanceof Uint8Array) ||
          record.length <= TAG_LEN ||
          record.length > MAX_RECORD_LEN
        ) {
          throw new NoiseError('record has a wrong length');
        }
        const plaintext = await this.receive.decrypt(NO_ASSOCIATED_DATA, record);
        this.received += 1;
        const kind = plaintext[0];
        if (!this.receivedFirst) {
          if (kind !== KIND_FINAL) {
            throw new NoiseError('the first record must hold a complete message');
          }
          this.receivedFirst = true;
        }
        if (kind !== KIND_PING) {
          return this.reassembler.feed(plaintext);
        }
        if (plaintext.length !== 1 + PING_BODY_LEN) {
          throw new NoiseError('a ping has a wrong length');
        }
        const count = new DataView(plaintext.buffer, plaintext.byteOffset + 1).getBigUint64(0);
        if (count < BigInt(this.acked) || count > BigInt(this.sent)) {
          throw new NoiseError('a ping has a wrong count');
        }
        this.acked = Number(count);
        return null;
      }),
    );
    this.receiveQueue = result.catch(() => undefined);
    return result;
  }

  private encrypt(plaintexts: Bytes[]): Promise<Bytes[]> {
    return this.poisoningOnFailure(async () => {
      const records: Bytes[] = [];
      for (const plaintext of plaintexts) {
        records.push(await this.send.encrypt(NO_ASSOCIATED_DATA, plaintext));
      }
      this.sent += records.length;
      return records;
    });
  }

  private async poisoningOnFailure<T>(work: () => Promise<T>): Promise<T> {
    if (this.failed) {
      throw new NoiseError('the channel failed earlier');
    }
    try {
      return await work();
    } catch (error) {
      this.failed = true;
      throw error;
    }
  }
}

export interface DeviceHandshakeOptions {
  deviceKey: X25519KeyPair;
  agentPublicKey: Bytes;
  prologue: Bytes;
  /** Test vectors only: production code never passes it. */
  ephemeral?: X25519KeyPair;
}

/** The device side of one connection. */
export class DeviceHandshake {
  private readonly noise: InitiatorHandshake;

  constructor(options: DeviceHandshakeOptions) {
    this.noise = new InitiatorHandshake({
      staticKey: options.deviceKey,
      remoteStatic: options.agentPublicKey,
      prologue: options.prologue,
      ephemeral: options.ephemeral,
    });
  }

  /** The first handshake message. */
  start(hello: DeviceHello): Promise<Bytes> {
    return this.noise.writeMessage1(encodeDeviceHello(hello));
  }

  async finish(message2: Bytes): Promise<SecureChannel> {
    const payload = await this.noise.readMessage2(message2);
    if (payload.length > 0) {
      throw new NoiseError('the second handshake message must carry no payload');
    }
    const { send, receive, handshakeHash } = this.noise.transportCiphers();
    return new SecureChannel(send, receive, handshakeHash);
  }
}
