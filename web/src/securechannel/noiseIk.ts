/**
 * `Noise_IK_25519_AESGCM_SHA256`, the device side.
 *
 * Written from the Noise Protocol Framework specification, revision 34
 * (https://noiseprotocol.org/noise.html). X25519, AES-256-GCM, SHA-256 and HMAC
 * come from WebCrypto; this module holds only the handshake logic. A device
 * never answers a handshake, so the responder side does not exist here.
 * PROTOCOL.md "proto-v8" is the contract. Nothing in the app uses this yet.
 */

export type Bytes = Uint8Array<ArrayBuffer>;

/** A handshake message or a record failed a check. The connection must close. */
export class NoiseError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'NoiseError';
  }
}

export const DH_LEN = 32;
export const TAG_LEN = 16;
export const MAX_NOISE_MESSAGE_LEN = 65535;

const HASH_LEN = 32;
const MESSAGE_1_MIN_LEN = DH_LEN + DH_LEN + TAG_LEN + TAG_LEN;
const MESSAGE_2_MIN_LEN = DH_LEN + TAG_LEN;
const PROTOCOL_NAME = 'Noise_IK_25519_AESGCM_SHA256';
const X25519 = { name: 'X25519' } as const;

/** The private part stays a non-extractable WebCrypto key. */
export interface X25519KeyPair {
  readonly privateKey: CryptoKey;
  readonly publicKey: Bytes;
}

export async function generateKeyPair(): Promise<X25519KeyPair> {
  const pair = await crypto.subtle.generateKey(X25519, false, ['deriveBits']);
  const publicKey = new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey));
  return { privateKey: pair.privateKey, publicKey };
}

export function concatBytes(...parts: Uint8Array[]): Bytes {
  const out = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

async function dh(privateKey: CryptoKey, publicKey: Bytes): Promise<Bytes> {
  if (publicKey.length !== DH_LEN) {
    throw new NoiseError('public key has a wrong length');
  }
  let shared: Bytes;
  try {
    const peer = await crypto.subtle.importKey('raw', publicKey, X25519, false, []);
    shared = new Uint8Array(
      await crypto.subtle.deriveBits({ name: 'X25519', public: peer }, privateKey, 256),
    );
  } catch {
    throw new NoiseError('key agreement failed');
  }
  if (shared.every((byte) => byte === 0)) {
    throw new NoiseError('key agreement failed');
  }
  return shared;
}

async function sha256(data: Bytes): Promise<Bytes> {
  return new Uint8Array(await crypto.subtle.digest('SHA-256', data));
}

async function hmacSha256(key: Bytes, data: Bytes): Promise<Bytes> {
  const hmacKey = await crypto.subtle.importKey(
    'raw',
    key,
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  return new Uint8Array(await crypto.subtle.sign('HMAC', hmacKey, data));
}

async function hkdf2(chainingKey: Bytes, inputKeyMaterial: Bytes): Promise<[Bytes, Bytes]> {
  const tempKey = await hmacSha256(chainingKey, inputKeyMaterial);
  const out1 = await hmacSha256(tempKey, Uint8Array.of(1));
  const out2 = await hmacSha256(tempKey, concatBytes(out1, Uint8Array.of(2)));
  return [out1, out2];
}

/** One direction of AES-256-GCM with the Noise counter as the nonce. */
export class CipherState {
  private readonly key: CryptoKey | null;
  private nonce = 0;

  private constructor(key: CryptoKey | null) {
    this.key = key;
  }

  static empty(): CipherState {
    return new CipherState(null);
  }

  static async fromKey(key: Bytes): Promise<CipherState> {
    return new CipherState(
      await crypto.subtle.importKey('raw', key, 'AES-GCM', false, ['encrypt', 'decrypt']),
    );
  }

  /**
   * The counter moves before the first `await`, so two calls that overlap can
   * never use one nonce. A decryption that fails ends the connection, so the
   * used-up nonce does not matter.
   */
  private takeNonce(): Bytes {
    if (this.nonce >= Number.MAX_SAFE_INTEGER) {
      throw new NoiseError('nonce space is used up');
    }
    const iv = new Uint8Array(12);
    new DataView(iv.buffer).setBigUint64(4, BigInt(this.nonce));
    this.nonce += 1;
    return iv;
  }

  async encrypt(associatedData: Bytes, plaintext: Bytes): Promise<Bytes> {
    if (this.key === null) throw new NoiseError('cipher has no key');
    const iv = this.takeNonce();
    return new Uint8Array(
      await crypto.subtle.encrypt(
        { name: 'AES-GCM', iv, additionalData: associatedData, tagLength: 128 },
        this.key,
        plaintext,
      ),
    );
  }

  async decrypt(associatedData: Bytes, ciphertext: Bytes): Promise<Bytes> {
    if (this.key === null) throw new NoiseError('cipher has no key');
    const iv = this.takeNonce();
    try {
      return new Uint8Array(
        await crypto.subtle.decrypt(
          { name: 'AES-GCM', iv, additionalData: associatedData, tagLength: 128 },
          this.key,
          ciphertext,
        ),
      );
    } catch {
      throw new NoiseError('message failed authentication');
    }
  }
}

class SymmetricState {
  hash: Bytes;
  private chainingKey: Bytes;
  private cipher = CipherState.empty();

  constructor() {
    this.hash = new Uint8Array(HASH_LEN);
    this.hash.set(new TextEncoder().encode(PROTOCOL_NAME));
    this.chainingKey = this.hash;
  }

  async mixKey(inputKeyMaterial: Bytes): Promise<void> {
    const [chainingKey, key] = await hkdf2(this.chainingKey, inputKeyMaterial);
    this.chainingKey = chainingKey;
    this.cipher = await CipherState.fromKey(key);
  }

  async mixHash(data: Bytes): Promise<void> {
    this.hash = await sha256(concatBytes(this.hash, data));
  }

  async encryptAndHash(plaintext: Bytes): Promise<Bytes> {
    const ciphertext = await this.cipher.encrypt(this.hash, plaintext);
    await this.mixHash(ciphertext);
    return ciphertext;
  }

  async decryptAndHash(ciphertext: Bytes): Promise<Bytes> {
    const plaintext = await this.cipher.decrypt(this.hash, ciphertext);
    await this.mixHash(ciphertext);
    return plaintext;
  }

  async split(): Promise<[CipherState, CipherState]> {
    const [key1, key2] = await hkdf2(this.chainingKey, new Uint8Array(0));
    return [await CipherState.fromKey(key1), await CipherState.fromKey(key2)];
  }
}

export interface InitiatorHandshakeOptions {
  staticKey: X25519KeyPair;
  remoteStatic: Bytes;
  prologue: Bytes;
  /** Test vectors only: production code never passes it. */
  ephemeral?: X25519KeyPair;
}

export interface TransportCiphers {
  send: CipherState;
  receive: CipherState;
  /** The channel binding value. */
  handshakeHash: Bytes;
}

type Step = 'start' | 'sent' | 'done' | 'failed';

export class InitiatorHandshake {
  private readonly state = new SymmetricState();
  private readonly options: InitiatorHandshakeOptions;
  private ephemeral: X25519KeyPair | null = null;
  private ciphers: TransportCiphers | null = null;
  private step: Step = 'start';

  constructor(options: InitiatorHandshakeOptions) {
    if (options.remoteStatic.length !== DH_LEN) {
      throw new TypeError('an X25519 public key has 32 bytes');
    }
    this.options = options;
  }

  /** A step that fails leaves the handshake unusable: the caller starts again. */
  private enter(expected: Step): void {
    if (this.step !== expected) {
      throw new NoiseError('handshake message out of order');
    }
    this.step = 'failed';
  }

  async writeMessage1(payload: Bytes = new Uint8Array(0)): Promise<Bytes> {
    if (payload.length > MAX_NOISE_MESSAGE_LEN - MESSAGE_1_MIN_LEN) {
      throw new RangeError('handshake payload is too long');
    }
    this.enter('start');
    const { staticKey, remoteStatic, prologue } = this.options;
    const state = this.state;
    const ephemeral = this.options.ephemeral ?? (await generateKeyPair());
    await state.mixHash(prologue);
    await state.mixHash(remoteStatic);
    await state.mixHash(ephemeral.publicKey);
    await state.mixKey(await dh(ephemeral.privateKey, remoteStatic));
    const encryptedStatic = await state.encryptAndHash(staticKey.publicKey);
    await state.mixKey(await dh(staticKey.privateKey, remoteStatic));
    const encryptedPayload = await state.encryptAndHash(payload);
    this.ephemeral = ephemeral;
    this.step = 'sent';
    return concatBytes(ephemeral.publicKey, encryptedStatic, encryptedPayload);
  }

  async readMessage2(message: Bytes): Promise<Bytes> {
    this.enter('sent');
    const ephemeral = this.ephemeral;
    if (ephemeral === null) {
      throw new NoiseError('handshake message out of order');
    }
    if (message.length < MESSAGE_2_MIN_LEN || message.length > MAX_NOISE_MESSAGE_LEN) {
      throw new NoiseError('handshake message has a wrong length');
    }
    const state = this.state;
    const remoteEphemeral = message.slice(0, DH_LEN);
    await state.mixHash(remoteEphemeral);
    await state.mixKey(await dh(ephemeral.privateKey, remoteEphemeral));
    await state.mixKey(await dh(this.options.staticKey.privateKey, remoteEphemeral));
    const payload = await state.decryptAndHash(message.slice(DH_LEN));
    const [send, receive] = await state.split();
    this.ciphers = { send, receive, handshakeHash: state.hash };
    this.step = 'done';
    return payload;
  }

  /** Valid after the second message. */
  transportCiphers(): TransportCiphers {
    if (this.ciphers === null) {
      throw new NoiseError('handshake is not complete');
    }
    return this.ciphers;
  }
}
