// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { KeyStoreError, SecureChannelKeyStore } from './keyStore';
import { generateKeyPair, type Bytes, type X25519KeyPair } from './noiseIk';

/**
 * The store runs on an in-memory IndexedDB. One factory is one browser
 * profile, so a second store on the same factory is a page reload or a second
 * tab. Every key is made at run time.
 */

// One ID starts with the other: a delete by key range must not reach the longer one.
const USER = 'user-1';
const OTHER_USER = 'user-10';

let profile: IDBFactory;

beforeEach(() => {
  profile = new IDBFactory();
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const openStore = (): SecureChannelKeyStore => new SecureChannelKeyStore(profile);

const openDatabase = (): Promise<IDBDatabase> =>
  new Promise((resolve, reject) => {
    const request = profile.open('mobaide-secure-channel');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error('open failed'));
  });

/** Every entry of the profile, as its key and its value. */
async function storedEntries(): Promise<[IDBValidKey, Record<string, unknown>][]> {
  const db = await openDatabase();
  const cursor = db.transaction('keys', 'readonly').objectStore('keys').openCursor();
  const entries: [IDBValidKey, Record<string, unknown>][] = [];
  await new Promise<void>((resolve, reject) => {
    cursor.onerror = () => reject(cursor.error ?? new Error('read failed'));
    cursor.onsuccess = () => {
      if (cursor.result === null) return resolve();
      entries.push([cursor.result.key, cursor.result.value as Record<string, unknown>]);
      cursor.result.continue();
    };
  });
  db.close();
  return entries;
}

/**
 * From now on a stored value that holds a key of these algorithms comes back
 * as null: WebKit bug 312279 does this to X25519 keys.
 */
function readBackAsNull(...algorithms: string[]): void {
  const clone = structuredClone;
  const holdsKey = (value: unknown): boolean => {
    if (value instanceof CryptoKey) return algorithms.includes(value.algorithm.name);
    if (typeof value !== 'object' || value === null || ArrayBuffer.isView(value)) return false;
    return Object.values(value).some(holdsKey);
  };
  vi.stubGlobal('structuredClone', (value: unknown) => (holdsKey(value) ? null : clone(value)));
}

const agentKey = async (): Promise<Bytes> => (await generateKeyPair()).publicKey;

/** Two key pairs hold the same private key when they agree on the same secret with one peer. */
async function sharedSecret(pair: X25519KeyPair, peer: X25519KeyPair): Promise<Uint8Array> {
  const algorithm = { name: 'X25519' };
  const peerKey = await crypto.subtle.importKey('raw', peer.publicKey, algorithm, false, []);
  return new Uint8Array(
    await crypto.subtle.deriveBits({ ...algorithm, public: peerKey }, pair.privateKey, 256),
  );
}

describe('SecureChannelKeyStore', () => {
  it('holds no key before one is asked for', async () => {
    const store = openStore();

    expect(await store.deviceKey(USER)).toBeNull();
    expect(await store.pinnedAgentKey(USER, 'agent-1')).toBeNull();
  });

  it('makes the device key once and keeps it across a reload', async () => {
    const created = await openStore().getOrCreateDeviceKey(USER);
    const peer = await generateKeyPair();

    const reloaded = await openStore().getOrCreateDeviceKey(USER);

    expect(reloaded.publicKey).toEqual(created.publicKey);
    expect(await sharedSecret(reloaded, peer)).toEqual(await sharedSecret(created, peer));
  });

  it('stores a private key that script cannot export', async () => {
    await openStore().getOrCreateDeviceKey(USER);

    const stored = await openStore().deviceKey(USER);

    expect(stored?.privateKey.extractable).toBe(false);
    if (stored === null) throw new Error('the device key is not stored');
    await expect(crypto.subtle.exportKey('pkcs8', stored.privateKey)).rejects.toThrow();
    await expect(crypto.subtle.exportKey('jwk', stored.privateKey)).rejects.toThrow();
    // The key itself, with no encrypted copy, and no trial entry stays.
    const entries = await storedEntries();
    expect(entries.map(([key]) => key)).toEqual([[USER, 'device']]);
    expect(Object.keys(entries[0]?.[1] ?? {}).sort()).toEqual(['privateKey', 'publicKey']);
  });

  it('stores the device key encrypted where a stored X25519 key reads back as null, and it works after a reload', async () => {
    readBackAsNull('X25519');

    const created = await openStore().getOrCreateDeviceKey(USER);
    const reloaded = await openStore().getOrCreateDeviceKey(USER);

    const peer = await generateKeyPair();
    expect(reloaded.publicKey).toEqual(created.publicKey);
    // The peer knows only the public key, so the private key belongs to it.
    expect(await sharedSecret(reloaded, peer)).toEqual(await sharedSecret(peer, reloaded));
    expect(reloaded.privateKey.extractable).toBe(false);
    const entries = await storedEntries();
    expect(entries.map(([key]) => key)).toEqual([[USER, 'device']]);
    expect(entries[0]?.[1]).toMatchObject({ wrapped: { wrappingKey: { extractable: false } } });
  });

  it('gives no device key when no stored form of it can be read back', async () => {
    readBackAsNull('X25519', 'AES-GCM');

    await expect(openStore().getOrCreateDeviceKey(USER)).rejects.toBeInstanceOf(KeyStoreError);
    await expect(openStore().getOrCreateDeviceKey(USER)).rejects.toBeInstanceOf(KeyStoreError);
  });

  it('ends with one device key when two tabs ask at the same time', async () => {
    const [first, second] = await Promise.all([
      openStore().getOrCreateDeviceKey(USER),
      openStore().getOrCreateDeviceKey(USER),
    ]);

    expect(second.publicKey).toEqual(first.publicKey);
    expect((await openStore().deviceKey(USER))?.publicKey).toEqual(first.publicKey);
  });

  it('keeps a pinned agent key across a reload until it is unpinned', async () => {
    const pinned = await agentKey();
    await openStore().pinAgentKey(USER, 'agent-1', pinned);

    expect(await openStore().pinnedAgentKey(USER, 'agent-1')).toEqual(pinned);
    expect(await openStore().pinnedAgentKey(USER, 'agent-2')).toBeNull();

    await openStore().unpinAgentKey(USER, 'agent-1');

    expect(await openStore().pinnedAgentKey(USER, 'agent-1')).toBeNull();
  });

  it('never replaces a different pinned key, only the replace call does', async () => {
    const store = openStore();
    const pinned = await agentKey();
    const other = await agentKey();
    await store.pinAgentKey(USER, 'agent-1', pinned);

    await store.pinAgentKey(USER, 'agent-1', pinned);
    await expect(store.pinAgentKey(USER, 'agent-1', other)).rejects.toBeInstanceOf(KeyStoreError);
    expect(await store.pinnedAgentKey(USER, 'agent-1')).toEqual(pinned);

    await store.replacePinnedAgentKey(USER, 'agent-1', other);
    expect(await openStore().pinnedAgentKey(USER, 'agent-1')).toEqual(other);
  });

  it.each([
    ['text', 'not a key'],
    ['an entry with no private key', { privateKey: null, publicKey: new Uint8Array(32) }],
  ])('reports a stored device key that is %s and never replaces it', async (_name, stored) => {
    const store = openStore();
    await store.getOrCreateDeviceKey(USER);
    await store.pinAgentKey(USER, 'agent-1', await agentKey());
    const db = await openDatabase();
    const broken = db.transaction('keys', 'readwrite');
    broken.objectStore('keys').put(stored, [USER, 'device']);
    broken.objectStore('keys').put('not a key', [USER, 'agent', 'agent-1']);
    await new Promise<void>((resolve) => {
      broken.oncomplete = () => resolve();
    });
    db.close();

    await expect(store.deviceKey(USER)).rejects.toBeInstanceOf(KeyStoreError);
    await expect(store.getOrCreateDeviceKey(USER)).rejects.toBeInstanceOf(KeyStoreError);
    await expect(store.pinnedAgentKey(USER, 'agent-1')).rejects.toBeInstanceOf(KeyStoreError);
    await expect(store.pinAgentKey(USER, 'agent-1', await agentKey())).rejects.toBeInstanceOf(
      KeyStoreError,
    );
    await expect(store.deviceKey(USER)).rejects.toBeInstanceOf(KeyStoreError);
  });

  it('gives each account its own device key and pinned keys', async () => {
    const store = openStore();
    const mine = await store.getOrCreateDeviceKey(USER);
    await store.pinAgentKey(USER, 'agent-1', await agentKey());

    expect(await store.deviceKey(OTHER_USER)).toBeNull();
    expect(await store.pinnedAgentKey(OTHER_USER, 'agent-1')).toBeNull();
    const theirs = await store.getOrCreateDeviceKey(OTHER_USER);
    expect(theirs.publicKey).not.toEqual(mine.publicKey);
    expect((await store.deviceKey(USER))?.publicKey).toEqual(mine.publicKey);
  });

  it('deletes the keys of one account only', async () => {
    const store = openStore();
    const theirDeviceKey = await store.getOrCreateDeviceKey(OTHER_USER);
    const theirPinnedKey = await agentKey();
    await store.pinAgentKey(OTHER_USER, 'agent-1', theirPinnedKey);
    const oldDeviceKey = await store.getOrCreateDeviceKey(USER);
    await store.pinAgentKey(USER, 'agent-1', await agentKey());
    await store.pinAgentKey(USER, 'agent-2', await agentKey());

    await store.deleteAccount(USER);

    const reloaded = openStore();
    expect(await reloaded.deviceKey(USER)).toBeNull();
    expect(await reloaded.pinnedAgentKey(USER, 'agent-1')).toBeNull();
    expect(await reloaded.pinnedAgentKey(USER, 'agent-2')).toBeNull();
    expect((await reloaded.deviceKey(OTHER_USER))?.publicKey).toEqual(theirDeviceKey.publicKey);
    expect(await reloaded.pinnedAgentKey(OTHER_USER, 'agent-1')).toEqual(theirPinnedKey);
    expect((await reloaded.getOrCreateDeviceKey(USER)).publicKey).not.toEqual(
      oldDeviceKey.publicKey,
    );
  });

  it('lists the pins of every account of the device, and not the device keys', async () => {
    const store = openStore();
    await store.getOrCreateDeviceKey(USER);
    const mine = await agentKey();
    const theirs = await agentKey();
    await store.pinAgentKey(USER, 'agent-1', mine);
    await store.pinAgentKey(OTHER_USER, 'agent-1', theirs);
    await store.pinAgentKey(OTHER_USER, 'agent-2', theirs);

    const byId = (a: { userId: string; agentId: string }, b: typeof a) =>
      `${a.userId}/${a.agentId}`.localeCompare(`${b.userId}/${b.agentId}`);
    expect((await openStore().devicePins()).sort(byId)).toEqual(
      [
        { userId: USER, agentId: 'agent-1', key: mine },
        { userId: OTHER_USER, agentId: 'agent-1', key: theirs },
        { userId: OTHER_USER, agentId: 'agent-2', key: theirs },
      ].sort(byId),
    );
    expect((await store.pinsForAgent('agent-2')).map((pin) => pin.userId)).toEqual([OTHER_USER]);
  });

  it('opens the database one time for many calls', async () => {
    const opens = vi.spyOn(profile, 'open');
    const store = openStore();

    await store.getOrCreateDeviceKey(USER);
    await store.pinAgentKey(USER, 'agent-1', await agentKey());
    await Promise.all([store.devicePins(), store.pinsForAgent('agent-1'), store.deviceKey(USER)]);

    expect(opens).toHaveBeenCalledTimes(1);
  });

  it('answers "cannot read", never "no key", after the database was deleted under the page', async () => {
    const store = openStore();
    await store.getOrCreateDeviceKey(USER);
    await store.pinAgentKey(USER, 'agent-1', await agentKey());

    // Another page, or the browser, deletes the site data while this page holds
    // the database open.
    await new Promise<void>((resolve, reject) => {
      const request = profile.deleteDatabase('mobaide-secure-channel');
      request.onsuccess = () => resolve();
      request.onerror = () => reject(request.error ?? new Error('delete failed'));
    });

    await expect(store.pinnedAgentKey(USER, 'agent-1')).rejects.toBeInstanceOf(KeyStoreError);
    await expect(store.devicePins()).rejects.toBeInstanceOf(KeyStoreError);
    await expect(store.getOrCreateDeviceKey(USER)).rejects.toBeInstanceOf(KeyStoreError);
    // A page that loads after the loss starts from an empty store.
    expect(await openStore().deviceKey(USER)).toBeNull();
  });
});

describe('the computers that the prompt of a device without a key named', () => {
  it('are kept for each account next to its keys, go with them, and are never written over a new device key', async () => {
    const store = openStore();
    const mine = await store.getOrCreateDeviceKey(USER);
    const theirs = await store.getOrCreateDeviceKey(OTHER_USER);
    await store.addAskedAgents(USER, ['agent-1'], mine.publicKey);
    await store.addAskedAgents(OTHER_USER, ['agent-2'], theirs.publicKey);
    await store.addAskedAgents(USER, ['agent-3', 'agent-1'], mine.publicKey);
    const beforeTheSignOut = await openStore().askedAgents(USER);

    await store.deleteAccount(USER);
    // A write that began before the sign-out lands after the next sign-in.
    await store.getOrCreateDeviceKey(USER);
    const late = store.addAskedAgents(USER, ['agent-1'], mine.publicKey);

    await expect(late).rejects.toBeInstanceOf(KeyStoreError);
    expect(beforeTheSignOut).toEqual(new Set(['agent-1', 'agent-3']));
    expect(await openStore().askedAgents(USER)).toEqual(new Set());
    expect(await openStore().askedAgents(OTHER_USER)).toEqual(new Set(['agent-2']));
  });
});

describe('the approval ticket that a device holds for an agent', () => {
  const STORED_AT = 1_800_000_000_000;
  const THIRTY_DAYS_MS = 30 * 24 * 60 * 60 * 1000;
  const TICKET = 'dGlja2V0LW9uZQ';

  const held = (ticket = TICKET) => ({ ticket, approverName: 'Pixel 8', storedAt: STORED_AT });

  /** An account with a device key, one pinned agent, and the ticket for that agent. */
  async function holding(userId = USER) {
    const store = openStore();
    const device = await store.getOrCreateDeviceKey(userId);
    const pinned = await agentKey();
    await store.pinAgentKey(userId, 'agent-1', pinned);
    await store.holdApprovalTicket(userId, 'agent-1', pinned, device.publicKey, held());
    return { store, device, pinned };
  }

  const ticketOf = async (userId: string): Promise<string | null> =>
    (await openStore().approvalTicket(userId, 'agent-1', STORED_AT))?.ticket ?? null;

  it('is stored only next to the exact agent key and device key that it was approved for', async () => {
    const store = openStore();
    const device = await store.getOrCreateDeviceKey(USER);
    const pinned = await agentKey();
    await store.pinAgentKey(USER, 'agent-1', pinned);
    const other = await agentKey();

    // Another key is pinned for the agent, the agent has no pin, the device key is another one.
    await expect(
      store.holdApprovalTicket(USER, 'agent-1', other, device.publicKey, held()),
    ).rejects.toBeInstanceOf(KeyStoreError);
    await expect(
      store.holdApprovalTicket(USER, 'agent-2', pinned, device.publicKey, held()),
    ).rejects.toBeInstanceOf(KeyStoreError);
    await expect(
      store.holdApprovalTicket(USER, 'agent-1', pinned, other, held()),
    ).rejects.toBeInstanceOf(KeyStoreError);
    expect(await store.approvalTickets(USER, STORED_AT)).toEqual(new Map());

    await store.holdApprovalTicket(USER, 'agent-1', pinned, device.publicKey, held());

    expect(await openStore().approvalTicket(USER, 'agent-1', STORED_AT)).toEqual(held());
    expect(await openStore().approvalTickets(USER, STORED_AT)).toEqual(
      new Map([['agent-1', held()]]),
    );
    expect(await ticketOf(OTHER_USER)).toBeNull();
    // A ticket is no pin: the list of pins does not change.
    expect(await store.devicePins()).toEqual([{ userId: USER, agentId: 'agent-1', key: pinned }]);
  });

  it.each([
    [
      'the read for one connection',
      async (store: SecureChannelKeyStore, now: number) =>
        (await store.approvalTicket(USER, 'agent-1', now))?.ticket ?? null,
    ],
    [
      'the read of every ticket at a page load',
      async (store: SecureChannelKeyStore, now: number) =>
        (await store.approvalTickets(USER, now)).get('agent-1')?.ticket ?? null,
    ],
  ])('goes for good 30 days after it was stored, at %s', async (_name, read) => {
    const { store } = await holding();
    const lastMoment = STORED_AT + THIRTY_DAYS_MS - 1;

    expect(await read(store, lastMoment)).toBe(TICKET);
    expect(await read(store, lastMoment + 1)).toBeNull();

    // Deleted, not hidden: a clock that goes back does not bring it back.
    expect(await ticketOf(USER)).toBeNull();
  });

  it.each([
    [
      'another key takes the place of the pin',
      async (store: SecureChannelKeyStore, _device: X25519KeyPair, other: Bytes) =>
        store.replacePinnedAgentKey(USER, 'agent-1', other),
    ],
    [
      'an enrolment replaces the pinned key',
      async (store: SecureChannelKeyStore, device: X25519KeyPair, other: Bytes) =>
        store.pinAgentKeyForDevice(USER, 'agent-1', other, device.publicKey, true),
    ],
    ['the pin is removed', async (store: SecureChannelKeyStore) => store.unpinAgentKey(USER, 'agent-1')],
    [
      'the keys of the account are deleted',
      async (store: SecureChannelKeyStore) => store.deleteAccount(USER),
    ],
  ])('is deleted when %s, and the ticket of another account stays', async (_name, change) => {
    await holding(OTHER_USER);
    const { store, device } = await holding();

    await change(store, device, await agentKey());

    expect(await ticketOf(USER)).toBeNull();
    expect(await ticketOf(OTHER_USER)).toBe(TICKET);
  });

  it('stays when the same key is pinned again', async () => {
    const { store, device, pinned } = await holding();

    await store.replacePinnedAgentKey(USER, 'agent-1', pinned);
    await store.pinAgentKeyForDevice(USER, 'agent-1', pinned, device.publicKey, true);

    expect(await ticketOf(USER)).toBe(TICKET);
  });

  it('drops only the ticket that a connection carried, never a newer one in its place', async () => {
    const { store, device, pinned } = await holding();
    const newer = 'dGlja2V0LXR3bw';
    await store.holdApprovalTicket(USER, 'agent-1', pinned, device.publicKey, held(newer));

    await store.dropApprovalTicket(USER, 'agent-1', TICKET);
    expect(await ticketOf(USER)).toBe(newer);

    await store.dropApprovalTicket(USER, 'agent-1', newer);
    expect(await ticketOf(USER)).toBeNull();
  });
});
