import {
  createCipheriv,
  createDecipheriv,
  createHash,
  createHmac,
  createPublicKey,
  diffieHellman,
  generateKeyPairSync,
  randomBytes,
  type KeyObject,
} from 'node:crypto';
import type { BrowserContext, Page, WebSocketRoute } from '@playwright/test';
import { SESSION } from './fixtures';

/**
 * A computer behind the secure channel.
 *
 * The app reaches an agent only through `/relay/ws/secure/…`, so a stub of an
 * HTTP route or of a plain socket is never asked. This one answers the Noise
 * handshake and speaks records (PROTOCOL.md "proto-v8").
 *
 * It shares no code with the app and uses only `node:crypto`: an error in the
 * channel code of the app then fails a spec, and does not cancel out here.
 */

const PURPOSES = { session_io: 1, sessions_list: 2, events: 3, autoscan: 4, requests: 5 } as const;
type PurposeName = keyof typeof PURPOSES;

const KEY_LEN = 32;
const TAG_LEN = 16;
const EMPTY = Buffer.alloc(0);
const RECORD_FINAL = 0;
const RECORD_MORE = 1;
const RECORD_PING = 2;
const MAX_BODY_LEN = 65_535 - TAG_LEN - 1;

/** The relay's close code for an agent whose tunnel is down. */
const AGENT_OFFLINE_CODE = 4012;

interface KeyPair {
  privateKey: KeyObject;
  publicKey: Buffer;
}

function newKeyPair(): KeyPair {
  const { privateKey, publicKey } = generateKeyPairSync('x25519');
  const { x } = publicKey.export({ format: 'jwk' });
  return { privateKey, publicKey: Buffer.from(x ?? '', 'base64url') };
}

function agree(privateKey: KeyObject, peer: Buffer): Buffer {
  const publicKey = createPublicKey({
    key: { kty: 'OKP', crv: 'X25519', x: peer.toString('base64url') },
    format: 'jwk',
  });
  return diffieHellman({ privateKey, publicKey });
}

function hkdf2(chainingKey: Buffer, input: Buffer): [Buffer, Buffer] {
  const mac = (key: Buffer, data: Buffer): Buffer => createHmac('sha256', key).update(data).digest();
  const temp = mac(chainingKey, input);
  const first = mac(temp, Buffer.of(1));
  return [first, mac(temp, Buffer.concat([first, Buffer.of(2)]))];
}

/** One direction of AES-256-GCM with the Noise counter as the nonce. */
class Cipher {
  private readonly key: Buffer;
  private counter = 0n;

  constructor(key: Buffer) {
    this.key = key;
  }

  private nonce(): Buffer {
    const iv = Buffer.alloc(12);
    iv.writeBigUInt64BE(this.counter, 4);
    this.counter += 1n;
    return iv;
  }

  encrypt(plaintext: Buffer, associated: Buffer = EMPTY): Buffer {
    const cipher = createCipheriv('aes-256-gcm', this.key, this.nonce());
    cipher.setAAD(associated);
    return Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()]);
  }

  decrypt(ciphertext: Buffer, associated: Buffer = EMPTY): Buffer {
    const decipher = createDecipheriv('aes-256-gcm', this.key, this.nonce());
    decipher.setAAD(associated);
    decipher.setAuthTag(ciphertext.subarray(-TAG_LEN));
    return Buffer.concat([decipher.update(ciphertext.subarray(0, -TAG_LEN)), decipher.final()]);
  }
}

function prologue(purpose: PurposeName, agentId: string, sessionId: string): Buffer {
  const agent = Buffer.from(agentId, 'utf8');
  const session = Buffer.from(sessionId, 'utf8');
  return Buffer.concat([
    Buffer.from('MobaideSecureChannel', 'utf8'),
    Buffer.of(1, PURPOSES[purpose], agent.length),
    agent,
    Buffer.of(session.length),
    session,
  ]);
}

/** The agent side of one connection: `Noise_IK_25519_AESGCM_SHA256`, then records. */
class AgentChannel {
  readonly devicePublicKey: Buffer;
  /** Handshake message 2. */
  readonly answer: Buffer;
  private readonly incoming: Cipher;
  private readonly outgoing: Cipher;
  private received = 0;
  private parts: Buffer[] = [];

  constructor(staticKey: KeyPair, context: Buffer, message1: Buffer) {
    let hash: Buffer = Buffer.alloc(KEY_LEN);
    hash.write('Noise_IK_25519_AESGCM_SHA256', 'utf8');
    let chainingKey: Buffer = hash;
    const mixHash = (data: Buffer): void => {
      hash = createHash('sha256').update(hash).update(data).digest();
    };
    const mixKey = (secret: Buffer): Cipher => {
      const [nextChainingKey, key] = hkdf2(chainingKey, secret);
      chainingKey = nextChainingKey;
      return new Cipher(key);
    };
    const open = (cipher: Cipher, ciphertext: Buffer): Buffer => {
      const plaintext = cipher.decrypt(ciphertext, hash);
      mixHash(ciphertext);
      return plaintext;
    };

    mixHash(context);
    mixHash(staticKey.publicKey);
    const deviceEphemeral = message1.subarray(0, KEY_LEN);
    mixHash(deviceEphemeral);
    const staticEnd = KEY_LEN + KEY_LEN + TAG_LEN;
    this.devicePublicKey = open(
      mixKey(agree(staticKey.privateKey, deviceEphemeral)),
      message1.subarray(KEY_LEN, staticEnd),
    );
    // The device hello. Opening it proves that the device holds its private key.
    open(mixKey(agree(staticKey.privateKey, this.devicePublicKey)), message1.subarray(staticEnd));

    const ephemeral = newKeyPair();
    mixHash(ephemeral.publicKey);
    mixKey(agree(ephemeral.privateKey, deviceEphemeral));
    const answerCipher = mixKey(agree(ephemeral.privateKey, this.devicePublicKey));
    this.answer = Buffer.concat([ephemeral.publicKey, answerCipher.encrypt(EMPTY, hash)]);

    const [fromDevice, fromAgent] = hkdf2(chainingKey, EMPTY);
    this.incoming = new Cipher(fromDevice);
    this.outgoing = new Cipher(fromAgent);
  }

  /** The message that this record completes, or `null`. */
  open(record: Buffer): Buffer | null {
    const plaintext = this.incoming.decrypt(record);
    this.received += 1;
    const kind = plaintext[0];
    if (kind === RECORD_PING) return null;
    this.parts.push(plaintext.subarray(1));
    if (kind === RECORD_MORE) return null;
    const message = Buffer.concat(this.parts);
    this.parts = [];
    return message;
  }

  seal(message: Buffer): Buffer[] {
    const records: Buffer[] = [];
    let offset = 0;
    do {
      const body = message.subarray(offset, offset + MAX_BODY_LEN);
      offset += body.length;
      const kind = offset < message.length ? RECORD_MORE : RECORD_FINAL;
      records.push(this.outgoing.encrypt(Buffer.concat([Buffer.of(kind), body])));
    } while (offset < message.length);
    return records;
  }

  /** Confirms every record that arrived so far. */
  ping(): Buffer {
    const plaintext = Buffer.alloc(9);
    plaintext[0] = RECORD_PING;
    plaintext.writeBigUInt64BE(BigInt(this.received), 1);
    return this.outgoing.encrypt(plaintext);
  }
}

/** One open connection of the app, after the open result `ok`. */
export interface AgentConnection {
  sessionId: string;
  send: (message: string | Buffer) => void;
  /** Assign it to read what the app sends. */
  onMessage: (message: Buffer) => void;
}

export interface AgentCall {
  method: string;
  /** With no query, for example `/api/sessions`. */
  path: string;
  query: Record<string, string>;
  body: unknown;
}

export interface AgentReply {
  status: number;
  body?: unknown;
}

export function ok(body: unknown): AgentReply {
  return { status: 200, body };
}

interface CallHandler {
  method: string;
  path: string | RegExp;
  reply: (call: AgentCall) => AgentReply;
}

export interface FakeAgentOptions {
  agentId?: string;
  /**
   * `true` (the default): this browser holds the pinned key of the agent
   * before the app starts. `false`: it does not, and the agent refuses every
   * device that brings no code from `pairingCode` or `enrolmentCode`.
   */
  enrolled?: boolean;
  /** The rows of `GET /api/sessions` and of the first events frame. */
  sessions?: unknown[];
}

/** The answer of an agent with no optional capability to `GET /api/version`. */
export function agentVersion(capabilities: Record<string, unknown> = {}) {
  return {
    name: 'mobaide-agent',
    server_version: '1.5.0',
    protocol_versions: [8, 9],
    min_client_version: 1,
    capabilities,
    latest_agent_version: null,
  };
}

export class FakeAgent {
  readonly agentId: string;
  online = true;
  /** Every call the app made, in order. */
  readonly calls: AgentCall[] = [];
  /** Runs for each terminal or chat connection. */
  onSession: (connection: AgentConnection) => void = () => undefined;
  private readonly key = newKeyPair();
  private readonly firstEvent: string;
  private readonly acceptsAnyDevice: boolean;
  private readonly enrolledDevices = new Set<string>();
  private readonly handlers: CallHandler[] = [];
  private readonly eventConnections = new Set<AgentConnection>();
  private pairingSecret: string | null = null;

  private constructor(options: FakeAgentOptions) {
    this.agentId = options.agentId ?? 'agent-00000001';
    this.acceptsAnyDevice = options.enrolled ?? true;
    const sessions = options.sessions ?? [];
    this.on('GET', '/api/sessions', () => ok(sessions));
    this.on('GET', '/api/version', () => ok(agentVersion()));
    this.firstEvent = JSON.stringify({ type: 'sessions.changed', payload: { sessions } });
  }

  /** Call it after `stubRelay`: the route that is registered last wins. */
  static async start(target: Page | BrowserContext, options: FakeAgentOptions = {}): Promise<FakeAgent> {
    const agent = new FakeAgent(options);
    await target.routeWebSocket(new RegExp(`/relay/ws/secure/${agent.agentId}/`), (ws) => {
      agent.accept(ws);
    });
    if (agent.acceptsAnyDevice) await target.addInitScript(agent.pinScript());
    return agent;
  }

  /** The newest handler of a route wins, as with `page.route`. */
  on(method: string, path: string | RegExp, reply: (call: AgentCall) => AgentReply): void {
    this.handlers.unshift({ method, path, reply });
  }

  sendEvent(type: string, payload: unknown): void {
    if (this.eventConnections.size === 0) throw new Error('no events connection is open');
    for (const connection of this.eventConnections) connection.send(JSON.stringify({ type, payload }));
  }

  /** The line of `mobaide-agent show-qr` for a computer that no account has yet. */
  pairingCode(nonce: string): string {
    return this.code(nonce, '');
  }

  /** The line of `mobaide-agent devices add`. */
  enrolmentCode(): string {
    return this.code('', this.agentId);
  }

  private code(nonce: string, agentId: string): string {
    this.pairingSecret = randomBytes(32).toString('hex');
    return [
      'MOBA2',
      'https://relay.test',
      nonce,
      'f'.repeat(64),
      String(Math.floor(Date.now() / 1000) + 3600),
      this.key.publicKey.toString('hex'),
      this.pairingSecret,
      agentId,
    ].join('|');
  }

  /**
   * Puts the pin into the key store before the app opens it. The app then finds
   * a pinned computer and makes its own device key. A source string, because
   * the e2e tsconfig has no DOM lib.
   */
  private pinScript(): string {
    return `{
      const request = indexedDB.open('mobaide-secure-channel', 1);
      request.onupgradeneeded = () => {
        request.result
          .createObjectStore('keys')
          .put(
            new Uint8Array(${JSON.stringify([...this.key.publicKey])}),
            ${JSON.stringify([SESSION.user_id, 'agent', this.agentId])},
          );
      };
      request.onsuccess = () => request.result.close();
    }`;
  }

  private accept(ws: WebSocketRoute): void {
    if (!this.online) {
      void ws.close({ code: AGENT_OFFLINE_CODE });
      return;
    }
    const url = new URL(ws.url());
    const purpose = url.pathname.split('/').at(-1) as PurposeName;
    const sessionId = url.searchParams.get('session_id') ?? '';
    let channel: AgentChannel | null = null;
    let connection: AgentConnection | null = null;
    ws.onMessage((frame) => {
      if (typeof frame === 'string') throw new Error('the app sent text to an agent');
      if (channel === null) {
        channel = new AgentChannel(this.key, prologue(purpose, this.agentId, sessionId), frame);
        ws.send(channel.answer);
        return;
      }
      const active = channel;
      const send = (message: string | Buffer): void => {
        for (const record of active.seal(Buffer.from(message))) ws.send(record);
      };
      const message = active.open(frame);
      if (message === null) return;
      if (connection !== null) {
        ws.send(active.ping());
        connection.onMessage(message);
        return;
      }
      const { pairing_secret: secret } = JSON.parse(message.toString('utf8')) as {
        pairing_secret?: string;
      };
      const refusal = this.refusal(active.devicePublicKey.toString('hex'), secret);
      send(JSON.stringify(refusal === null ? { ok: true } : { ok: false, error: refusal }));
      if (refusal !== null) return;
      connection = { sessionId, send, onMessage: () => undefined };
      this.serve(purpose, connection);
    });
    ws.onClose((code, reason) => {
      if (connection !== null) this.eventConnections.delete(connection);
      void ws.close({ code, reason });
    });
  }

  private refusal(device: string, secret: string | undefined): string | null {
    if (secret !== undefined) {
      if (secret !== this.pairingSecret) return 'pairing_refused';
      this.pairingSecret = null;
      this.enrolledDevices.add(device);
      return null;
    }
    return this.acceptsAnyDevice || this.enrolledDevices.has(device) ? null : 'device_not_enrolled';
  }

  private serve(purpose: PurposeName, connection: AgentConnection): void {
    if (purpose === 'events') {
      this.eventConnections.add(connection);
      connection.send(this.firstEvent);
    } else if (purpose === 'session_io') {
      this.onSession(connection);
    } else if (purpose === 'requests') {
      connection.onMessage = (message) => {
        this.answer(connection, message);
      };
    }
  }

  private answer(connection: AgentConnection, message: Buffer): void {
    const { request_id, method, path, query, body } = JSON.parse(message.toString('utf8')) as {
      request_id: string;
      method: string;
      path: string;
      query?: Record<string, string>;
      body?: unknown;
    };
    const call: AgentCall = { method, path, query: query ?? {}, body };
    this.calls.push(call);
    const handler = this.handlers.find(
      (candidate) =>
        candidate.method === method &&
        (typeof candidate.path === 'string' ? candidate.path === path : candidate.path.test(path)),
    );
    const reply = handler?.reply(call) ?? { status: 404, body: { detail: 'Not Found' } };
    connection.send(JSON.stringify({ request_id, ...reply }));
  }
}
