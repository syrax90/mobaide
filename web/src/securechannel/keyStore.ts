/**
 * Where a browser keeps its secure channel keys: one device key for each
 * signed-in account, the agent public keys pinned for that account, and next
 * to each pin the approval ticket that this device still holds for that agent.
 *
 * The device private key is a non-extractable WebCrypto key in IndexedDB, so
 * script can use it but cannot copy it. Where the browser cannot read such a
 * key back, the store holds it encrypted with a non-extractable AES-GCM key. A
 * browser that clears site data loses the key, and the device must be enrolled
 * again.
 *
 * The store never replaces a key by itself. A read that fails rejects, and a
 * stored value that is not valid rejects with `KeyStoreError`: "cannot read" is
 * never "no key".
 */
import { isValidAgentId } from '../protocol/ids';
import { DH_LEN, dh, generateKeyPair, type Bytes, type X25519KeyPair } from './noiseIk';

const DB_NAME = 'mobaide-secure-channel';
const DB_VERSION = 1;
const STORE = 'keys';
const X25519 = { name: 'X25519' } as const;

function deviceKeyId(userId: string): IDBValidKey {
  return [userId, 'device'];
}

function agentKeyId(userId: string, agentId: string): IDBValidKey {
  return [userId, 'agent', agentId];
}

function ticketId(userId: string, agentId: string): IDBValidKey {
  return [userId, 'ticket', agentId];
}

function askedId(userId: string): IDBValidKey {
  return [userId, 'asked'];
}

/** Where a new key is tried before it is stored. No account has this key. */
const TRIAL_ID: IDBValidKey = ['', 'trial'];

/** PROTOCOL.md "Secure channel approval ticket": a ticket goes 30 days after it was stored. */
export const APPROVAL_TICKET_LIFETIME_MS = 30 * 24 * 60 * 60 * 1000;

/**
 * An approval ticket that this device holds for one agent. The ticket is a
 * secret until the agent took it: it stays in this store and in no log.
 */
export interface HeldApprovalTicket {
  ticket: string;
  /** The name of the device that approved this one. */
  approverName: string;
  /** When the ticket was stored, in Unix milliseconds. */
  storedAt: number;
}

/** The store holds a value that it cannot use, or a call would replace a pinned key. */
export class KeyStoreError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'KeyStoreError';
  }
}

function settled<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error('IndexedDB request failed'));
  });
}

/** A private key in PKCS #8 form, encrypted with a key that script cannot export. */
interface WrappedPrivateKey {
  wrappingKey: CryptoKey;
  iv: Bytes;
  data: Bytes;
}

type StoredDeviceKey = X25519KeyPair | { publicKey: Bytes; wrapped: WrappedPrivateKey };

function asStoredDeviceKey(value: unknown): StoredDeviceKey | null {
  if (value === undefined) return null;
  const { privateKey, wrapped, publicKey } = (value ?? {}) as Partial<
    X25519KeyPair & { wrapped: WrappedPrivateKey }
  >;
  if (publicKey instanceof Uint8Array && publicKey.length === DH_LEN) {
    if (privateKey) return { privateKey, publicKey };
    if (wrapped !== undefined) return { wrapped, publicKey };
  }
  throw new KeyStoreError('the stored device key is not valid');
}

/** Not inside a transaction: WebCrypto ends it. */
async function openDeviceKey(stored: StoredDeviceKey): Promise<X25519KeyPair> {
  if ('privateKey' in stored) return stored;
  const { wrappingKey, iv, data } = stored.wrapped;
  try {
    const privateKey = await crypto.subtle.unwrapKey(
      'pkcs8',
      data,
      wrappingKey,
      { name: 'AES-GCM', iv },
      X25519,
      false,
      ['deriveBits'],
    );
    return { privateKey, publicKey: stored.publicKey };
  } catch {
    throw new KeyStoreError('the stored device key is not valid');
  }
}

/**
 * A new device key for a browser that cannot read an X25519 key back. The
 * private key must be extractable to be wrapped, so script could copy it until
 * this returns. That is why it is only the fallback.
 */
async function generateWrappedKey(): Promise<StoredDeviceKey> {
  const pair = await crypto.subtle.generateKey(X25519, true, ['deriveBits']);
  const wrappingKey = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, [
    'wrapKey',
    'unwrapKey',
  ]);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.wrapKey('pkcs8', pair.privateKey, wrappingKey, {
    name: 'AES-GCM',
    iv,
  });
  return {
    publicKey: new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey)),
    wrapped: { wrappingKey, iv, data: new Uint8Array(data) },
  };
}

/** Whether a key pair works: both sides of a key agreement get one secret. */
async function agrees(pair: X25519KeyPair): Promise<boolean> {
  const peer = await generateKeyPair();
  const [here, there] = await Promise.all([
    dh(pair.privateKey, peer.publicKey),
    dh(peer.privateKey, pair.publicKey),
  ]);
  return sameBytes(here, there);
}

function asPublicKey(value: unknown): Bytes | null {
  if (value === undefined) return null;
  if (!(value instanceof Uint8Array) || value.length !== DH_LEN) {
    throw new KeyStoreError('the stored agent key is not valid');
  }
  return new Uint8Array(value);
}

/** `null` for no ticket, and for a stored value that is not one or is too old. */
function asHeldTicket(value: unknown, now: number): HeldApprovalTicket | null {
  const { ticket, approverName, storedAt } = (value ?? {}) as Partial<HeldApprovalTicket>;
  if (
    typeof ticket !== 'string' ||
    typeof approverName !== 'string' ||
    typeof storedAt !== 'number' ||
    !(now - storedAt < APPROVAL_TICKET_LIFETIME_MS)
  ) {
    return null;
  }
  return { ticket, approverName, storedAt };
}

function checkPublicKey(publicKey: Bytes): void {
  if (publicKey.length !== DH_LEN) {
    throw new RangeError('an X25519 public key has 32 bytes');
  }
}

function checkAgentId(agentId: string): void {
  if (!isValidAgentId(agentId)) {
    throw new RangeError('the agent ID is not valid');
  }
}

/** One pinned agent key of this device, with the account that pinned it. */
export interface DevicePin {
  userId: string;
  agentId: string;
  key: Bytes;
}

function sameBytes(a: Bytes, b: Bytes): boolean {
  return a.length === b.length && a.every((byte, index) => byte === b[index]);
}

export class SecureChannelKeyStore {
  private readonly factory: IDBFactory;
  // The browser makes an empty database when the old one is gone. A database
  // that this page already used and that is made again was lost meanwhile:
  // from then on every call rejects, so "lost" is never read as "no key".
  private usedBefore = false;
  private lost = false;
  // One open database for the page. Every agent connection and every agent
  // API call reads the pins, and opening the database each time costs more
  // than the read.
  private db: IDBDatabase | null = null;
  private opening: Promise<IDBDatabase> | null = null;

  constructor(factory: IDBFactory = indexedDB) {
    this.factory = factory;
  }

  async deviceKey(userId: string): Promise<X25519KeyPair | null> {
    const stored = asStoredDeviceKey(
      await this.run('readonly', (store) => settled(store.get(deviceKeyId(userId)))),
    );
    return stored === null ? null : openDeviceKey(stored);
  }

  /**
   * The key is made outside the transaction, because an IndexedDB transaction
   * ends while WebCrypto works. The transaction then keeps the key that is
   * already stored, so two tabs that start together end with one key.
   *
   * Resolves only with a key that was read back from the store and works.
   */
  async getOrCreateDeviceKey(userId: string): Promise<X25519KeyPair> {
    const existing = await this.deviceKey(userId);
    if (existing !== null) return existing;
    let fresh: StoredDeviceKey = await generateKeyPair();
    // Safari reads an X25519 key back as null (WebKit bugs 312279 and 328001).
    if (!(await this.canReadBack(fresh))) fresh = await generateWrappedKey();
    await this.run('readwrite', async (store) => {
      const stored = asStoredDeviceKey(await settled(store.get(deviceKeyId(userId))));
      if (stored === null) await settled(store.put(fresh, deviceKeyId(userId)));
    });
    const stored = await this.deviceKey(userId);
    if (stored === null || !(await agrees(stored))) {
      throw new KeyStoreError('the new device key cannot be read back');
    }
    return stored;
  }

  /**
   * Whether this browser gives a stored key back in a form that works. The
   * trial entry lives in one transaction only, so no other page meets it.
   */
  private async canReadBack(key: StoredDeviceKey): Promise<boolean> {
    try {
      const value: unknown = await this.run('readwrite', async (store) => {
        await settled(store.put(key, TRIAL_ID));
        const stored: unknown = await settled(store.get(TRIAL_ID));
        await settled(store.delete(TRIAL_ID));
        return stored;
      });
      const stored = asStoredDeviceKey(value);
      return stored !== null && (await agrees(await openDeviceKey(stored)));
    } catch {
      return false;
    }
  }

  async pinnedAgentKey(userId: string, agentId: string): Promise<Bytes | null> {
    return asPublicKey(
      await this.run('readonly', (store) => settled(store.get(agentKeyId(userId, agentId)))),
    );
  }

  /** Every agent key pinned for one account, by agent ID. */
  async pinnedAgentKeys(userId: string): Promise<Map<string, Bytes>> {
    // An agent entry is `[userId, 'agent', agentId]`. A shorter array sorts
    // before it and an array sorts after every string, so this range holds
    // exactly the agent entries of this account.
    const range = IDBKeyRange.bound([userId, 'agent'], [userId, 'agent', []]);
    return this.run('readonly', async (store) => {
      const [ids, values] = await Promise.all([
        settled(store.getAllKeys(range)),
        settled(store.getAll(range) as IDBRequest<unknown[]>),
      ]);
      const pinned = new Map<string, Bytes>();
      ids.forEach((id, index) => {
        const agentId = Array.isArray(id) ? id[2] : undefined;
        const key = asPublicKey(values[index]);
        if (typeof agentId !== 'string' || key === null) {
          throw new KeyStoreError('the stored agent key is not valid');
        }
        pinned.set(agentId, key);
      });
      return pinned;
    });
  }

  /**
   * Every pin for one agent ID, under any account of this device. The relay
   * names the account at sign-in, so "may this device use plaintext for this
   * agent" must not depend on the account alone.
   */
  async pinsForAgent(agentId: string): Promise<DevicePin[]> {
    return (await this.devicePins()).filter((pin) => pin.agentId === agentId);
  }

  /** Every pinned agent key of this device, under every account. */
  async devicePins(): Promise<DevicePin[]> {
    return this.run('readonly', async (store) => {
      // Two requests for the whole store: both come back in key order.
      const [ids, values] = await Promise.all([
        settled(store.getAllKeys()),
        settled(store.getAll() as IDBRequest<unknown[]>),
      ]);
      const pins: DevicePin[] = [];
      ids.forEach((id, index) => {
        if (!Array.isArray(id) || id.length !== 3 || id[1] !== 'agent') return;
        const [userId, , agentId] = id;
        const key = asPublicKey(values[index]);
        if (typeof userId !== 'string' || typeof agentId !== 'string' || key === null) {
          throw new KeyStoreError('the stored agent key is not valid');
        }
        pins.push({ userId, agentId, key });
      });
      return pins;
    });
  }

  /**
   * Pins an agent key for the device key that proved itself to that agent, in
   * one transaction. Rejects with `KeyStoreError` when the account no longer
   * holds that device key (a sign-out deleted it meanwhile), so a pin never
   * outlives the key that it belongs to and no key comes back. Without
   * `replace` it also rejects when a different key is pinned.
   */
  async pinAgentKeyForDevice(
    userId: string,
    agentId: string,
    publicKey: Bytes,
    devicePublicKey: Bytes,
    replace: boolean,
  ): Promise<void> {
    checkAgentId(agentId);
    checkPublicKey(publicKey);
    await this.run('readwrite', async (store) => {
      const device = asStoredDeviceKey(await settled(store.get(deviceKeyId(userId))));
      if (device === null || !sameBytes(device.publicKey, devicePublicKey)) {
        throw new KeyStoreError('the device key of this account is gone');
      }
      const pinned = asPublicKey(await settled(store.get(agentKeyId(userId, agentId))));
      if (pinned !== null && !sameBytes(pinned, publicKey)) {
        if (!replace) throw new KeyStoreError('a different key is pinned for this agent');
        // A ticket belongs to the key that it was approved for.
        await settled(store.delete(ticketId(userId, agentId)));
      }
      await settled(store.put(new Uint8Array(publicKey), agentKeyId(userId, agentId)));
    });
  }

  /**
   * Pins the key of a newly paired agent. Rejects with `KeyStoreError` when a
   * different key is already pinned for it: only `replacePinnedAgentKey`
   * changes a pin.
   */
  async pinAgentKey(userId: string, agentId: string, publicKey: Bytes): Promise<void> {
    checkAgentId(agentId);
    checkPublicKey(publicKey);
    await this.run('readwrite', async (store) => {
      const pinned = asPublicKey(await settled(store.get(agentKeyId(userId, agentId))));
      if (pinned !== null && !sameBytes(pinned, publicKey)) {
        throw new KeyStoreError('a different key is pinned for this agent');
      }
      if (pinned === null) {
        await settled(store.put(new Uint8Array(publicKey), agentKeyId(userId, agentId)));
      }
    });
  }

  /** Call only after the user confirmed that they pair this computer again. */
  async replacePinnedAgentKey(userId: string, agentId: string, publicKey: Bytes): Promise<void> {
    checkAgentId(agentId);
    checkPublicKey(publicKey);
    await this.run('readwrite', async (store) => {
      const pinned = asPublicKey(await settled(store.get(agentKeyId(userId, agentId))));
      if (pinned !== null && !sameBytes(pinned, publicKey)) {
        await settled(store.delete(ticketId(userId, agentId)));
      }
      await settled(store.put(new Uint8Array(publicKey), agentKeyId(userId, agentId)));
    });
  }

  async unpinAgentKey(userId: string, agentId: string): Promise<void> {
    await this.run('readwrite', async (store) => {
      await settled(store.delete(ticketId(userId, agentId)));
      await settled(store.delete(agentKeyId(userId, agentId)));
    });
  }

  /**
   * Stores the approval ticket for an agent next to its pin, in one
   * transaction. Rejects with `KeyStoreError` when the account no longer
   * holds that device key, or does not pin exactly this agent key: a ticket
   * never outlives the keys that it was approved for.
   */
  async holdApprovalTicket(
    userId: string,
    agentId: string,
    agentPublicKey: Bytes,
    devicePublicKey: Bytes,
    held: HeldApprovalTicket,
  ): Promise<void> {
    checkAgentId(agentId);
    await this.run('readwrite', async (store) => {
      const device = asStoredDeviceKey(await settled(store.get(deviceKeyId(userId))));
      if (device === null || !sameBytes(device.publicKey, devicePublicKey)) {
        throw new KeyStoreError('the device key of this account is gone');
      }
      const pinned = asPublicKey(await settled(store.get(agentKeyId(userId, agentId))));
      if (pinned === null || !sameBytes(pinned, agentPublicKey)) {
        throw new KeyStoreError('the ticket is for a key that is not pinned');
      }
      await settled(store.put({ ...held }, ticketId(userId, agentId)));
    });
  }

  /** The ticket that this device holds for one agent. One that is 30 days old goes. */
  async approvalTicket(
    userId: string,
    agentId: string,
    now: number = Date.now(),
  ): Promise<HeldApprovalTicket | null> {
    const stored: unknown = await this.run('readonly', (store) =>
      settled(store.get(ticketId(userId, agentId))),
    );
    if (stored === undefined) return null;
    const held = asHeldTicket(stored, now);
    if (held === null) await this.dropApprovalTicket(userId, agentId);
    return held;
  }

  /** Every ticket that one account holds, by agent ID. Those that are 30 days old go. */
  async approvalTickets(
    userId: string,
    now: number = Date.now(),
  ): Promise<Map<string, HeldApprovalTicket>> {
    // The same kind of range as for the agent entries of an account.
    const range = IDBKeyRange.bound([userId, 'ticket'], [userId, 'ticket', []]);
    const [ids, values] = await this.run('readonly', (store) =>
      Promise.all([
        settled(store.getAllKeys(range)),
        settled(store.getAll(range) as IDBRequest<unknown[]>),
      ]),
    );
    const tickets = new Map<string, HeldApprovalTicket>();
    for (const [index, id] of ids.entries()) {
      const agentId: unknown = Array.isArray(id) ? id[2] : undefined;
      if (typeof agentId !== 'string') continue;
      const held = asHeldTicket(values[index], now);
      if (held === null) await this.dropApprovalTicket(userId, agentId);
      else tickets.set(agentId, held);
    }
    return tickets;
  }

  /**
   * Deletes the ticket for one agent. With `ticket`, only that one: a newer
   * ticket that took its place stays.
   */
  async dropApprovalTicket(userId: string, agentId: string, ticket?: string): Promise<void> {
    await this.run('readwrite', async (store) => {
      if (ticket !== undefined) {
        const stored = (await settled(store.get(ticketId(userId, agentId)))) as
          | Partial<HeldApprovalTicket>
          | undefined;
        if (stored?.ticket !== ticket) return;
      }
      await settled(store.delete(ticketId(userId, agentId)));
    });
  }

  /**
   * The agents that the prompt of a device without a key named for one
   * account (PROTOCOL.md "Secure channel client rules"). Kept with the keys,
   * so the sign-out that deletes them deletes this set too.
   */
  async askedAgents(userId: string): Promise<Set<string>> {
    const stored: unknown = await this.run('readonly', (store) =>
      settled(store.get(askedId(userId))),
    );
    if (stored === undefined) return new Set();
    const agentIds = Array.isArray(stored) ? (stored as unknown[]).filter(isValidAgentId) : null;
    if (agentIds === null || agentIds.length !== (stored as unknown[]).length) {
      throw new KeyStoreError('the stored asked agents are not valid');
    }
    return new Set(agentIds);
  }

  /**
   * Adds agents to that set, in one transaction. Rejects with `KeyStoreError`
   * when the account no longer holds that device key: the set never outlives
   * the keys that it was stored with.
   */
  async addAskedAgents(
    userId: string,
    agentIds: readonly string[],
    devicePublicKey: Bytes,
  ): Promise<void> {
    agentIds.forEach(checkAgentId);
    await this.run('readwrite', async (store) => {
      const device = asStoredDeviceKey(await settled(store.get(deviceKeyId(userId))));
      if (device === null || !sameBytes(device.publicKey, devicePublicKey)) {
        throw new KeyStoreError('the device key of this account is gone');
      }
      const stored: unknown = await settled(store.get(askedId(userId)));
      const current = Array.isArray(stored) ? (stored as unknown[]).filter(isValidAgentId) : [];
      await settled(store.put([...new Set([...current, ...agentIds])], askedId(userId)));
    });
  }

  /** Deletes the device key, every pinned agent key, every ticket and the asked agents of one account. */
  async deleteAccount(userId: string): Promise<void> {
    // Every key of this account is an array that starts with the user ID, and
    // an array sorts after every string, so this range holds exactly those keys.
    const range = IDBKeyRange.bound([userId], [userId, []]);
    await this.run('readwrite', (store) => settled(store.delete(range)));
  }

  /** Whether the store holds a device key, a pin or a ticket of this account. */
  async hasAccountKeys(userId: string): Promise<boolean> {
    const range = IDBKeyRange.bound([userId], [userId, []]);
    return (await this.run('readonly', (store) => settled(store.count(range)))) > 0;
  }

  /** The open database of this page. It opens the database only when there is none. */
  private open(): Promise<IDBDatabase> {
    if (this.lost) {
      return Promise.reject(new KeyStoreError('the key store was lost while the page was open'));
    }
    if (this.db !== null) return Promise.resolve(this.db);
    this.opening ??= this.openDatabase().finally(() => {
      this.opening = null;
    });
    return this.opening;
  }

  private async openDatabase(): Promise<IDBDatabase> {
    const request = this.factory.open(DB_NAME, DB_VERSION);
    let created = false;
    request.onupgradeneeded = () => {
      created = true;
      request.result.createObjectStore(STORE);
    };
    const db = await settled(request);
    if (created && this.usedBefore) {
      this.lost = true;
      db.close();
      throw new KeyStoreError('the key store was lost while the page was open');
    }
    this.usedBefore = true;
    // Another page deletes or changes the database, or the browser closes it
    // (the user cleared the site data). The handle goes; the next call opens
    // the database again, and that open finds a store that was made anew.
    db.onversionchange = () => {
      this.dropDatabase(db);
    };
    db.onclose = () => {
      this.dropDatabase(db);
    };
    this.db = db;
    return db;
  }

  private dropDatabase(db: IDBDatabase): void {
    if (this.db === db) this.db = null;
    db.close();
  }

  private async transaction(mode: IDBTransactionMode): Promise<IDBTransaction> {
    const db = await this.open();
    try {
      return db.transaction(STORE, mode);
    } catch {
      // The handle closed between two calls. One new open, with its check.
      this.dropDatabase(db);
      return (await this.open()).transaction(STORE, mode);
    }
  }

  private async run<T>(
    mode: IDBTransactionMode,
    work: (store: IDBObjectStore) => Promise<T>,
  ): Promise<T> {
    const transaction = await this.transaction(mode);
    const done = new Promise<void>((resolve, reject) => {
      transaction.oncomplete = () => resolve();
      transaction.onabort = () =>
        reject(transaction.error ?? new Error('IndexedDB transaction aborted'));
    });
    // The work can fail first; the abort that follows must not be an unhandled rejection.
    done.catch(() => undefined);
    let result: T;
    try {
      result = await work(transaction.objectStore(STORE));
    } catch (error) {
      try {
        transaction.abort();
      } catch {
        // The transaction ended already.
      }
      throw error;
    }
    await done;
    return result;
  }
}
