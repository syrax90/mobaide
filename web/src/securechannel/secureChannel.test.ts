// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { bytesToHex, hexToBytes, readFixture } from '../protocol/__fixtures__/load';
import {
  CipherState,
  InitiatorHandshake,
  NoiseError,
  type Bytes,
  type X25519KeyPair,
} from './noiseIk';
import {
  DeviceHandshake,
  MAX_FRAGMENT_BODY_LEN,
  MAX_MESSAGE_LEN,
  MAX_RECORD_LEN,
  SecureChannel,
  buildPrologue,
  cleanDeviceName,
  encodeDeviceHello,
  fragmentMessage,
  type DeviceHello,
  type Purpose,
} from './secureChannel';

/**
 * The web arm of `tests/protocol_fixtures/secure_channel/` (PROTOCOL.md
 * "proto-v8"), shared with the agent, Android and iOS. A browser is only the
 * device side of a handshake, so `rejected_message_1` does not run here. Every
 * key comes from the fixtures or is made at run time.
 */

interface PublicVector {
  name: string;
  prologue_hex: string;
  initiator_static_private_hex: string;
  initiator_ephemeral_private_hex: string;
  responder_static_public_hex: string;
  handshake_hash_hex?: string;
  messages: { payload_hex: string; ciphertext_hex: string }[];
}

interface HandshakeCase {
  name: string;
  purpose: number;
  agent_id: string;
  session_id: string;
  device_hello: DeviceHello;
  message_1_hex: string;
  message_2_hex: string;
  handshake_hash_hex: string;
  records: {
    from: 'device' | 'agent';
    record_hex: string;
    message_hex?: string;
    ping?: boolean;
    count?: number;
  }[];
}

interface HandshakeFile {
  keys: Record<string, string>;
  prologues: {
    name: string;
    purpose: number;
    agent_id: string;
    session_id: string;
    prologue_hex: string;
  }[];
  handshakes: HandshakeCase[];
  rejected_message_2_handshake: string;
  rejected_message_2: { name: string; message_2_hex: string; agent_static_public_hex?: string }[];
  device_names: { name: string; raw: string; clean: string }[];
}

interface LowOrderKeysFile {
  handshake: string;
  keys: { name: string; public_key_hex: string; message_2_hex: string }[];
}

interface StreamCase {
  name: string;
  ping?: boolean;
  message_hex?: string;
  message_pattern?: string;
  message_len?: number;
  records: { kind: string; body_len: number; record_hex?: string; record_sha256_hex?: string }[];
}

type RecordSource = { hex: string } | { blob: string } | { zero_bytes: number };

interface RecordsFile {
  limits: Record<string, number>;
  key_hex: string;
  stream: StreamCase[];
  rejected_records: {
    name: string;
    records: RecordSource[];
    accepted_records: number;
    max_message_len?: number;
  }[];
  blobs: Record<string, string>;
}

const publicFile = readFixture<{ vectors: PublicVector[] }>('secure_channel/noise_ik_public.json');
const handshakeFile = readFixture<HandshakeFile>('secure_channel/handshake.json');
const lowOrderFile = readFixture<LowOrderKeysFile>('secure_channel/low_order_keys.json');
const recordsFile = readFixture<RecordsFile>('secure_channel/records.json');

const bytes = (hex: string): Bytes => new Uint8Array(hexToBytes(hex));

/** The fixed DER header of an X25519 private key in PKCS #8; the 32 key bytes follow. */
const PKCS8_X25519_PREFIX = '302e020100300506032b656e04220420';

/**
 * WebCrypto takes no raw private key, so a vector key comes in as PKCS #8. The
 * public part comes from the platform library through the JWK form.
 */
async function testKeyPair(privateKeyHex: string): Promise<X25519KeyPair> {
  const der = bytes(PKCS8_X25519_PREFIX + privateKeyHex);
  const algorithm = { name: 'X25519' };
  const extractable = await crypto.subtle.importKey('pkcs8', der, algorithm, true, ['deriveBits']);
  const jwk = await crypto.subtle.exportKey('jwk', extractable);
  if (jwk.x === undefined) throw new Error('the key has no public part');
  return {
    privateKey: await crypto.subtle.importKey('pkcs8', der, algorithm, false, ['deriveBits']),
    publicKey: new Uint8Array(Buffer.from(jwk.x, 'base64url')),
  };
}

const fixtureKey = (name: string): Promise<X25519KeyPair> =>
  testKeyPair(handshakeFile.keys[`${name}_private_hex`] ?? '');

const prologueOf = (source: { purpose: number; agent_id: string; session_id: string }): Bytes =>
  buildPrologue(source.purpose as Purpose, source.agent_id, source.session_id);

async function deviceFor(
  testCase: HandshakeCase,
  options: { agentPublicKeyHex?: string; freshEphemeral?: boolean } = {},
): Promise<DeviceHandshake> {
  return new DeviceHandshake({
    deviceKey: await fixtureKey('device_static'),
    agentPublicKey: bytes(
      options.agentPublicKeyHex ?? handshakeFile.keys.agent_static_public_hex ?? '',
    ),
    prologue: prologueOf(testCase),
    ephemeral: options.freshEphemeral === true ? undefined : await fixtureKey('device_ephemeral'),
  });
}

/** Both directions use the record key, so one channel can open what another sealed. */
async function recordChannel(maxMessageLen = MAX_MESSAGE_LEN): Promise<SecureChannel> {
  const key = bytes(recordsFile.key_hex);
  return new SecureChannel(
    await CipherState.fromKey(key),
    await CipherState.fromKey(key),
    new Uint8Array(0),
    maxMessageLen,
  );
}

function recordBytes(source: RecordSource): Bytes {
  if ('hex' in source) return bytes(source.hex);
  if ('blob' in source) return bytes(recordsFile.blobs[`${source.blob}_hex`] ?? '');
  return new Uint8Array(source.zero_bytes);
}

function messageOf(testCase: StreamCase): Bytes {
  if (testCase.message_hex !== undefined) return bytes(testCase.message_hex);
  expect(testCase.message_pattern).toBe('index_mod_251');
  return Uint8Array.from({ length: testCase.message_len ?? 0 }, (_, index) => index % 251);
}

async function sha256Hex(data: Bytes): Promise<string> {
  return bytesToHex(new Uint8Array(await crypto.subtle.digest('SHA-256', data)));
}

describe('public Noise IK vectors', () => {
  it('has a vector that pins the handshake hash', () => {
    expect(publicFile.vectors.some((vector) => vector.handshake_hash_hex !== undefined)).toBe(true);
  });

  it.each(publicFile.vectors)('passes $name on the initiator side', async (vector) => {
    const handshake = new InitiatorHandshake({
      staticKey: await testKeyPair(vector.initiator_static_private_hex),
      remoteStatic: bytes(vector.responder_static_public_hex),
      prologue: bytes(vector.prologue_hex),
      ephemeral: await testKeyPair(vector.initiator_ephemeral_private_hex),
    });
    const [first, second, ...transport] = vector.messages;
    if (first === undefined || second === undefined) throw new Error('no handshake messages');
    expect(transport.length).toBeGreaterThanOrEqual(2);

    expect(bytesToHex(await handshake.writeMessage1(bytes(first.payload_hex)))).toBe(
      first.ciphertext_hex,
    );
    expect(bytesToHex(await handshake.readMessage2(bytes(second.ciphertext_hex)))).toBe(
      second.payload_hex,
    );
    const ciphers = handshake.transportCiphers();
    if (vector.handshake_hash_hex !== undefined) {
      expect(bytesToHex(ciphers.handshakeHash)).toBe(vector.handshake_hash_hex);
    }

    const noAssociatedData = new Uint8Array(0);
    for (const [index, message] of transport.entries()) {
      if (index % 2 === 0) {
        const sealed = await ciphers.send.encrypt(noAssociatedData, bytes(message.payload_hex));
        expect(bytesToHex(sealed), `transport message ${index}`).toBe(message.ciphertext_hex);
      } else {
        const opened = await ciphers.receive.decrypt(
          noAssociatedData,
          bytes(message.ciphertext_hex),
        );
        expect(bytesToHex(opened), `transport message ${index}`).toBe(message.payload_hex);
      }
    }
  });
});

describe('secure channel handshake vectors', () => {
  it('has cases to run', () => {
    expect(handshakeFile.prologues.length).toBeGreaterThan(0);
    expect(handshakeFile.handshakes.length).toBeGreaterThan(0);
    expect(handshakeFile.rejected_message_2.length).toBeGreaterThan(0);
  });

  it.each(handshakeFile.prologues)('builds the prologue $name', (testCase) => {
    expect(bytesToHex(prologueOf(testCase))).toBe(testCase.prologue_hex);
  });

  it.each(handshakeFile.handshakes)(
    'gives the messages, the hash and the records of $name',
    async (testCase) => {
      const device = await deviceFor(testCase);

      expect(bytesToHex(await device.start(testCase.device_hello))).toBe(testCase.message_1_hex);
      const channel = await device.finish(bytes(testCase.message_2_hex));
      expect(bytesToHex(channel.handshakeHash)).toBe(testCase.handshake_hash_hex);

      expect(new Set(testCase.records.map((record) => record.from))).toEqual(
        new Set(['device', 'agent']),
      );
      for (const record of testCase.records) {
        if (record.from === 'device' && record.ping === true) {
          expect(bytesToHex(await channel.ping())).toBe(record.record_hex);
        } else if (record.from === 'device') {
          const sealed = await channel.seal(bytes(record.message_hex ?? ''));
          expect(sealed.map(bytesToHex)).toEqual([record.record_hex]);
        } else if (record.ping === true) {
          expect(await channel.open(bytes(record.record_hex))).toBeNull();
          expect(channel.recordsAcked).toBe(record.count);
        } else {
          const opened = await channel.open(bytes(record.record_hex));
          expect(opened === null ? null : bytesToHex(opened)).toBe(record.message_hex);
        }
      }
      expect(channel.recordsSent).toBe(
        testCase.records.filter((record) => record.from === 'device').length,
      );
    },
  );

  const base = handshakeFile.handshakes.find(
    (testCase) => testCase.name === handshakeFile.rejected_message_2_handshake,
  );

  it.each(handshakeFile.rejected_message_2)(
    'refuses the second message $name and stays failed',
    async (testCase) => {
      if (base === undefined) throw new Error('the base handshake is missing');
      const device = await deviceFor(base, { agentPublicKeyHex: testCase.agent_static_public_hex });
      await device.start(base.device_hello);

      await expect(device.finish(bytes(testCase.message_2_hex))).rejects.toBeInstanceOf(NoiseError);
      await expect(device.finish(bytes(base.message_2_hex))).rejects.toBeInstanceOf(NoiseError);
    },
  );

  it.each(lowOrderFile.keys)(
    'refuses the key $name, which gives the all-zero secret, in the answer and as the pinned key',
    async (key) => {
      const lowOrderBase = handshakeFile.handshakes.find(
        (testCase) => testCase.name === lowOrderFile.handshake,
      );
      if (lowOrderBase === undefined) throw new Error('the base handshake is missing');

      const device = await deviceFor(lowOrderBase);
      await device.start(lowOrderBase.device_hello);
      await expect(device.finish(bytes(key.message_2_hex))).rejects.toBeInstanceOf(NoiseError);

      const pinned = await deviceFor(lowOrderBase, { agentPublicKeyHex: key.public_key_hex });
      await expect(pinned.start(lowOrderBase.device_hello)).rejects.toBeInstanceOf(NoiseError);
    },
  );

  it('uses a fresh ephemeral key and refuses an answer made for another one', async () => {
    const testCase = handshakeFile.handshakes[0];
    if (testCase === undefined) throw new Error('no handshake vector');
    const first = await deviceFor(testCase, { freshEphemeral: true });
    const second = await deviceFor(testCase, { freshEphemeral: true });

    const firstMessage = bytesToHex(await first.start(testCase.device_hello));

    expect(bytesToHex(await second.start(testCase.device_hello))).not.toBe(firstMessage);
    expect(firstMessage).not.toBe(testCase.message_1_hex);
    await expect(first.finish(bytes(testCase.message_2_hex))).rejects.toBeInstanceOf(NoiseError);
  });
});

describe('device name vectors', () => {
  it.each(handshakeFile.device_names)('cleans $name to a name the hello takes', (testCase) => {
    const clean = cleanDeviceName(testCase.raw);

    expect(clean).toBe(testCase.clean);
    expect(() => encodeDeviceHello({ name: clean, platform: 'web' })).not.toThrow();
  });
});

describe('secure channel record vectors', () => {
  it('has cases to run', () => {
    expect(recordsFile.stream.length).toBeGreaterThan(0);
    expect(recordsFile.rejected_records.length).toBeGreaterThan(0);
  });

  it('has the limits of the shared vectors', () => {
    expect(recordsFile.limits).toEqual({
      max_record_len: MAX_RECORD_LEN,
      max_fragment_body_len: MAX_FRAGMENT_BODY_LEN,
      max_message_len: MAX_MESSAGE_LEN,
    });
  });

  it('takes one complete message as the first record of a channel', async () => {
    const channel = await recordChannel();
    const first = recordsFile.stream[0];
    if (first === undefined) throw new Error('no stream vector');

    await expect(channel.ping()).rejects.toBeInstanceOf(RangeError);
    await expect(channel.seal(new Uint8Array(MAX_FRAGMENT_BODY_LEN + 1))).rejects.toBeInstanceOf(
      RangeError,
    );

    // Neither refusal used a nonce or closed the channel.
    expect((await channel.seal(messageOf(first))).map(bytesToHex)).toEqual([
      first.records[0]?.record_hex,
    ]);
  });

  const messageCases = recordsFile.stream.filter((testCase) => testCase.ping !== true);

  it.each(messageCases)('cuts $name into the fragments of the vector', (testCase) => {
    const fragments = fragmentMessage(messageOf(testCase));

    expect(
      fragments.map((fragment) => ({
        kind: fragment[0] === 0 ? 'final' : 'more',
        body_len: fragment.length - 1,
      })),
    ).toEqual(testCase.records.map(({ kind, body_len }) => ({ kind, body_len })));
  });

  // No call waits for the one before it: the order of the calls alone must
  // give the order of the records and of the messages.
  it('seals and opens the whole stream in call order', async () => {
    const sender = await recordChannel();
    const receiver = await recordChannel();
    const stream = recordsFile.stream;
    expect(stream.some((testCase) => testCase.ping === true)).toBe(true);

    const sealed = await Promise.all(
      stream.map((testCase) =>
        testCase.ping === true
          ? sender.ping().then((record) => [record])
          : sender.seal(messageOf(testCase)),
      ),
    );

    for (const [index, testCase] of stream.entries()) {
      const described = await Promise.all(
        (sealed[index] ?? []).map(async (record, position) =>
          testCase.records[position]?.record_hex !== undefined
            ? { record_hex: bytesToHex(record) }
            : { record_sha256_hex: await sha256Hex(record) },
        ),
      );
      expect(described, testCase.name).toEqual(
        testCase.records.map(({ record_hex, record_sha256_hex }) =>
          record_hex !== undefined ? { record_hex } : { record_sha256_hex },
        ),
      );
    }

    const opened = await Promise.all(sealed.flat().map((record) => receiver.open(record)));
    const digests = await Promise.all(
      opened.map(async (message) => (message === null ? null : sha256Hex(message))),
    );
    // Only the last record of a message gives the message; a ping gives nothing.
    const expected: (string | null)[] = [];
    for (const [index, testCase] of stream.entries()) {
      const records = sealed[index]?.length ?? 0;
      expected.push(...Array.from({ length: records - 1 }, () => null));
      expected.push(testCase.ping === true ? null : await sha256Hex(messageOf(testCase)));
    }
    expect(digests).toEqual(expected);
  });

  // PROTOCOL.md "Secure channel flow control": a sender seals each fragment
  // just before it goes out. The records must not differ from those of `seal`.
  it('gives the records of the vectors when it seals one fragment per step', async () => {
    const sender = await recordChannel();

    for (const testCase of recordsFile.stream) {
      const records: Bytes[] = [];
      if (testCase.ping === true) {
        records.push(await sender.ping());
      } else {
        const sealer = sender.sealByFragment(messageOf(testCase));
        expect(sealer.remaining, testCase.name).toBe(testCase.records.length);
        while (sealer.remaining > 0) records.push(await sealer.next());
        await expect(sealer.next()).rejects.toBeInstanceOf(RangeError);
      }
      const described = await Promise.all(
        records.map(async (record, position) =>
          testCase.records[position]?.record_hex !== undefined
            ? { record_hex: bytesToHex(record) }
            : { record_sha256_hex: await sha256Hex(record) },
        ),
      );
      expect(described, testCase.name).toEqual(
        testCase.records.map(({ record_hex, record_sha256_hex }) =>
          record_hex !== undefined ? { record_hex } : { record_sha256_hex },
        ),
      );
    }
    expect(() => sender.sealByFragment(new Uint8Array(MAX_MESSAGE_LEN + 1))).toThrow(RangeError);
  });

  it('lets a ping take the counter between two fragments of one message', async () => {
    const sender = await recordChannel();
    const receiver = await recordChannel();
    const long = Uint8Array.from({ length: 2 * MAX_FRAGMENT_BODY_LEN + 5 }, (_, index) => index % 251);
    const [first] = await sender.seal(new Uint8Array([1]));
    if (first === undefined) throw new Error('no record');
    const sealer = sender.sealByFragment(long);

    const wire = [first, await sealer.next(), await sender.ping(), await sealer.next()];
    wire.push(await sender.ping(), await sealer.next());

    const opened: (Bytes | null)[] = [];
    for (const record of wire) opened.push(await receiver.open(record));
    expect(opened.slice(0, 5)).toEqual([new Uint8Array([1]), null, null, null, null]);
    expect(opened[5]).toEqual(long);
    expect(sender.recordsSent).toBe(6);
  });

  it('refuses a first message that needs more than one record, also fragment by fragment', async () => {
    const sender = await recordChannel();
    const sealer = sender.sealByFragment(new Uint8Array(MAX_FRAGMENT_BODY_LEN + 1));

    await expect(sealer.next()).rejects.toBeInstanceOf(RangeError);
    expect(sender.recordsSent).toBe(0);
  });

  // The record a new channel takes first: a channel that failed must refuse it too.
  const validFirstRecord = recordsFile.rejected_records.find(
    (testCase) => testCase.name === 'replayed',
  )?.records[0];

  it.each(recordsFile.rejected_records)(
    'refuses $name and stays closed',
    async (testCase) => {
      if (validFirstRecord === undefined) throw new Error('the replayed case is missing');
      const channel = await recordChannel(testCase.max_message_len);
      const wire = testCase.records.map(recordBytes);
      const refused = wire[testCase.accepted_records];
      if (refused === undefined) throw new Error('no record to refuse');

      for (const record of wire.slice(0, testCase.accepted_records)) {
        await channel.open(record);
      }

      await expect(channel.open(refused)).rejects.toBeInstanceOf(NoiseError);
      await expect(channel.open(recordBytes(validFirstRecord))).rejects.toBeInstanceOf(NoiseError);
      await expect(channel.seal(new Uint8Array(0))).rejects.toBeInstanceOf(NoiseError);
    },
  );
});
