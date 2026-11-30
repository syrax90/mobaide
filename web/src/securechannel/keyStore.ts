/**
 * Where a browser keeps its secure channel keys: one device key for each
 * signed-in account, and the agent public keys pinned for that account.
 *
 * The device private key is a non-extractable WebCrypto key in IndexedDB, so
 * script can use it but cannot copy it. A browser that clears site data loses
 * the key, and the device must be enrolled again.
 *
 * The store never replaces a key by itself. A read that fails rejects, and a
 * stored value that is not valid rejects with `KeyStoreError`: "cannot read" is
 * never "no key".
 *
 * Nothing in the app uses this yet: no key is made before the secure channel
 * is turned on.
 */
import { DH_LEN, generateKeyPair, type Bytes, type X25519KeyPair } from './noiseIk';

const DB_NAME = 'mobaide-secure-channel';
const DB_VERSION = 1;
const STORE = 'keys';

function deviceKeyId(userId: string): IDBValidKey {
  return [userId, 'device'];
}

function agentKeyId(userId: string, agentId: string): IDBValidKey {
  return [userId, 'agent', agentId];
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

function asKeyPair(value: unknown): X25519KeyPair | null {
  if (value === undefined) return null;
  const { privateKey, publicKey } = (value ?? {}) as Partial<X25519KeyPair>;
  if (
    privateKey === undefined ||
    !(publicKey instanceof Uint8Array) ||
    publicKey.length !== DH_LEN
  ) {
    throw new KeyStoreError('the stored device key is not valid');
  }
  return { privateKey, publicKey };
}

function asPublicKey(value: unknown): Bytes | null {
  if (value === undefined) return null;
  if (!(value instanceof Uint8Array) || value.length !== DH_LEN) {
    throw new KeyStoreError('the stored agent key is not valid');
  }
  return new Uint8Array(value);
}

function checkPublicKey(publicKey: Bytes): void {
  if (publicKey.length !== DH_LEN) {
    throw new RangeError('an X25519 public key has 32 bytes');
  }
}

function sameBytes(a: Bytes, b: Bytes): boolean {
  return a.length === b.length && a.every((byte, index) => byte === b[index]);
}

export class SecureChannelKeyStore {
  private readonly factory: IDBFactory;

  constructor(factory: IDBFactory = indexedDB) {
    this.factory = factory;
  }

  async deviceKey(userId: string): Promise<X25519KeyPair | null> {
    return asKeyPair(await this.run('readonly', (store) => settled(store.get(deviceKeyId(userId)))));
  }

  /**
   * The key is made outside the transaction, because an IndexedDB transaction
   * ends while WebCrypto works. The transaction then keeps the key that is
   * already stored, so two tabs that start together end with one key.
   */
  async getOrCreateDeviceKey(userId: string): Promise<X25519KeyPair> {
    const existing = await this.deviceKey(userId);
    if (existing !== null) return existing;
    const fresh = await generateKeyPair();
    return this.run('readwrite', async (store) => {
      const stored = asKeyPair(await settled(store.get(deviceKeyId(userId))));
      if (stored !== null) return stored;
      await settled(store.put(fresh, deviceKeyId(userId)));
      return fresh;
    });
  }

  async pinnedAgentKey(userId: string, agentId: string): Promise<Bytes | null> {
    return asPublicKey(
      await this.run('readonly', (store) => settled(store.get(agentKeyId(userId, agentId)))),
    );
  }

  /**
   * Pins the key of a newly paired agent. Rejects with `KeyStoreError` when a
   * different key is already pinned for it: only `replacePinnedAgentKey`
   * changes a pin.
   */
  async pinAgentKey(userId: string, agentId: string, publicKey: Bytes): Promise<void> {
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
    checkPublicKey(publicKey);
    await this.run('readwrite', (store) =>
      settled(store.put(new Uint8Array(publicKey), agentKeyId(userId, agentId))),
    );
  }

  async unpinAgentKey(userId: string, agentId: string): Promise<void> {
    await this.run('readwrite', (store) => settled(store.delete(agentKeyId(userId, agentId))));
  }

  /** Deletes the device key and every pinned agent key of one account. */
  async deleteAccount(userId: string): Promise<void> {
    // Every key of this account is an array that starts with the user ID, and
    // an array sorts after every string, so this range holds exactly those keys.
    const range = IDBKeyRange.bound([userId], [userId, []]);
    await this.run('readwrite', (store) => settled(store.delete(range)));
  }

  private async open(): Promise<IDBDatabase> {
    const request = this.factory.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      request.result.createObjectStore(STORE);
    };
    return settled(request);
  }

  private async run<T>(
    mode: IDBTransactionMode,
    work: (store: IDBObjectStore) => Promise<T>,
  ): Promise<T> {
    const db = await this.open();
    try {
      const transaction = db.transaction(STORE, mode);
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
    } finally {
      db.close();
    }
  }
}
