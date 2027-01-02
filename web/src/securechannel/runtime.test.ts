// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { settle } from '../realtime/__testing__/fakeSocket';
import { APPROVAL_REFUSALS_KEY, approvalMarksStore } from './approvalMarks';
import { keyFingerprint } from './keyFingerprint';
import { SecureChannelKeyStore } from './keyStore';
import { generateKeyPair, type Bytes } from './noiseIk';
import {
  activateAccount,
  deleteAccountKeys,
  holdAgentConnections,
  holdApprovalTicket,
  installSecureChannelRuntime,
  noteSecureOutcome,
  onAgentSecurityChange,
  pinEnrolledAgent,
  reloadAccountKeys,
  resolveAgentSecurity,
  useSecureChannelStore,
  type BroadcastLike,
  type SecureChannelRuntime,
} from './runtime';
import type { SecureSocketOutcome } from './secureSocket';

/**
 * The runtime on a real key store in an in-memory IndexedDB. One factory is
 * one browser profile, so a second store on it is another tab.
 */

const USER = 'user-1';
const AGENT = 'agent-1';
/** No account of this device has a pin for the agent. */
const NOT_ENROLLED = { mode: 'blocked', reason: 'notEnrolled' };

let profile: IDBFactory;

beforeEach(() => {
  profile = new IDBFactory();
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
});

afterEach(() => {
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const agentKey = async (): Promise<Bytes> => (await generateKeyPair()).publicKey;

function install(over: Partial<SecureChannelRuntime> = {}) {
  const store = new SecureChannelKeyStore(profile);
  const session = { userId: USER as string | null };
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => session.userId,
    x25519Supported: () => Promise.resolve(true),
    ...over,
  });
  return { store, session, otherTab: new SecureChannelKeyStore(profile) };
}

describe('resolveAgentSecurity', () => {
  it('opens nothing before the secure channel is installed', async () => {
    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'notReady' });
  });

  it('opens no agent connection for a signed-out browser', async () => {
    const { session } = install();
    session.userId = null;

    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'signedOut' });
  });

  it.each([
    ['empty', ''],
    ['blank', '   '],
    ['with a control character', 'user\u0000'],
    ['too long', 'u'.repeat(129)],
  ])('takes a user ID that is %s as no account, also for an agent with no pin', async (_name, bad) => {
    const { session } = install();
    session.userId = bad;

    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'signedOut' });
  });

  it('makes the device key at sign-in and opens nothing to an agent with no pin', async () => {
    const { store } = install();

    expect(await resolveAgentSecurity(AGENT)).toEqual(NOT_ENROLLED);

    expect(await store.deviceKey(USER)).not.toBeNull();
    expect(useSecureChannelStore.getState().keys).toBe('ready');
  });

  it('gives a pinned agent the secure route with the keys of this account', async () => {
    const { store } = install();
    const key = await agentKey();
    await store.pinAgentKey(USER, AGENT, key);

    const security = await resolveAgentSecurity(AGENT);

    if (security.mode !== 'secure') throw new Error(`unexpected mode ${security.mode}`);
    expect(security.agentKey).toEqual(key);
    expect(security.deviceKey.publicKey).toEqual((await store.deviceKey(USER))?.publicKey);
    expect(useSecureChannelStore.getState().pinned.get(AGENT)).toBe(await keyFingerprint(key));
    expect(await resolveAgentSecurity('agent-2')).toEqual(NOT_ENROLLED);
  });

  it('sees a pin that another tab stored, at the next connection', async () => {
    const { otherTab } = install();
    expect(await resolveAgentSecurity(AGENT)).toEqual(NOT_ENROLLED);

    await otherTab.pinAgentKey(USER, AGENT, await agentKey());

    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');
  });

  it('blocks every agent when the key store cannot be read', async () => {
    const { store } = install();
    await store.pinAgentKey(USER, AGENT, await agentKey());
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');

    const failing = vi.spyOn(store, 'pinsForAgent').mockRejectedValue(new Error('disk'));
    const blocked = { mode: 'blocked', reason: 'keysUnreadable' };
    expect(await resolveAgentSecurity(AGENT)).toEqual(blocked);
    failing.mockRestore();

    // Also for an agent with no pin: nobody knows which agents had one.
    expect(await resolveAgentSecurity('agent-2')).toEqual(blocked);
    expect(useSecureChannelStore.getState().keys).toBe('unreadable');

    await reloadAccountKeys();
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');
  });

  it('blocks every agent when the browser has no key store', async () => {
    install({ keyStore: null });

    expect(await resolveAgentSecurity(AGENT)).toEqual({
      mode: 'blocked',
      reason: 'keysUnreadable',
    });
  });

  it('blocks every agent in a browser without X25519, pinned or not, and makes no key', async () => {
    const { store } = install({ x25519Supported: () => Promise.resolve(false) });
    await store.pinAgentKey(USER, AGENT, await agentKey());
    const blocked = { mode: 'blocked', reason: 'browserUnsupported' };

    expect(await resolveAgentSecurity(AGENT)).toEqual(blocked);
    // Not "not enrolled": this browser could not use an approval either.
    expect(await resolveAgentSecurity('agent-2')).toEqual(blocked);
    expect(await store.deviceKey(USER)).toBeNull();
  });

  it('holds every connection to an agent until its enrolment connection is complete', async () => {
    const { store } = install();
    const release = holdAgentConnections(AGENT);
    let resolved: string | null = null;
    const pending = resolveAgentSecurity(AGENT).then((security) => {
      resolved = security.mode;
    });

    expect(await resolveAgentSecurity('agent-2')).toEqual(NOT_ENROLLED);
    await settle();
    expect(resolved).toBeNull();

    await store.pinAgentKey(USER, AGENT, await agentKey());
    release();
    await pending;
    expect(resolved).toBe('secure');
  });
});

describe('the keys of an account', () => {
  it('are gone for a sign-in that follows an account deletion at once', async () => {
    const { store, session } = install();
    await store.pinAgentKey(USER, AGENT, await agentKey());
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');
    const oldDeviceKey = (await store.deviceKey(USER))?.publicKey;

    deleteAccountKeys(USER);
    session.userId = null;
    activateAccount(null);
    session.userId = USER;
    activateAccount(USER);

    expect(await resolveAgentSecurity(AGENT)).toEqual(NOT_ENROLLED);
    expect((await store.deviceKey(USER))?.publicKey).not.toEqual(oldDeviceKey);
  });

  it('stay marked for deletion when the key store refuses, and go at the next start before any key is used', async () => {
    const marked = { userIds: [] as string[] };
    const deletionMarkers = {
      read: () => [...marked.userIds],
      write: (userIds: string[]) => {
        marked.userIds = [...userIds];
      },
    };
    const { store, session } = install({ deletionMarkers });
    await store.pinAgentKey(USER, AGENT, await agentKey());
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');
    const oldDeviceKey = (await store.deviceKey(USER))?.publicKey;
    const refusing = vi.spyOn(store, 'deleteAccount').mockRejectedValue(new Error('disk'));

    deleteAccountKeys(USER);
    session.userId = null;
    activateAccount(null);
    session.userId = USER;
    activateAccount(USER);

    // The old keys are still in the store. They are not used, and no agent
    // counts as "not enrolled" while the deletion waits.
    const blocked = { mode: 'blocked', reason: 'keysUnreadable' };
    expect(await resolveAgentSecurity(AGENT)).toEqual(blocked);
    expect(await resolveAgentSecurity('agent-2')).toEqual(blocked);
    expect(marked.userIds).toEqual([USER]);
    expect((await store.deviceKey(USER))?.publicKey).toEqual(oldDeviceKey);

    // The page loads again. Only the marker outside the key store is left.
    refusing.mockRestore();
    installSecureChannelRuntime(null);
    const next = install({ deletionMarkers });

    expect(await resolveAgentSecurity(AGENT)).toEqual(NOT_ENROLLED);
    expect(marked.userIds).toEqual([]);
    expect(await next.store.pinnedAgentKey(USER, AGENT)).toBeNull();
    expect((await next.store.deviceKey(USER))?.publicKey).not.toEqual(oldDeviceKey);
  });

  it('belong to one account, and a pin of another account of this device has its own reason', async () => {
    const { store, session } = install();
    await store.pinAgentKey(USER, AGENT, await agentKey());
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');

    // The relay names the account at sign-in. Another name must not hide the pin.
    session.userId = 'user-2';

    expect(await resolveAgentSecurity(AGENT)).toEqual({ mode: 'blocked', reason: 'otherAccount' });
    expect(useSecureChannelStore.getState().pinned.size).toBe(0);
    expect(useSecureChannelStore.getState().pinnedElsewhere.has(AGENT)).toBe(true);
    expect(await resolveAgentSecurity('agent-2')).toEqual(NOT_ENROLLED);
    expect(await store.pinnedAgentKey(USER, AGENT)).not.toBeNull();
  });
});

describe('what the connections of a pinned agent learned', () => {
  it('counts failed handshakes in a row and forgets them after a good one', async () => {
    install();
    await resolveAgentSecurity(AGENT);

    for (let attempt = 0; attempt < 3; attempt += 1) {
      noteSecureOutcome(AGENT, { kind: 'handshakeFailed' });
    }
    expect(useSecureChannelStore.getState().handshakeFailures.get(AGENT)).toBe(3);

    noteSecureOutcome(AGENT, { kind: 'handshakeDone' });
    expect(useSecureChannelStore.getState().handshakeFailures.has(AGENT)).toBe(false);
  });

  it('marks the device as removed only for the refusal device_not_enrolled, until a connection opens', async () => {
    install();
    await resolveAgentSecurity(AGENT);

    noteSecureOutcome(AGENT, { kind: 'refused', error: 'open_refused' });
    expect(useSecureChannelStore.getState().notEnrolled.has(AGENT)).toBe(false);

    noteSecureOutcome(AGENT, { kind: 'refused', error: 'device_not_enrolled' });
    expect(useSecureChannelStore.getState().notEnrolled.has(AGENT)).toBe(true);

    noteSecureOutcome(AGENT, { kind: 'opened' });
    expect(useSecureChannelStore.getState().notEnrolled.has(AGENT)).toBe(false);
  });
});

describe('"this device was removed from this computer"', () => {
  function savedRemovals() {
    const saved = new Map<string, string[]>();
    return {
      saved,
      removedAgents: {
        read: (userId: string) => saved.get(userId) ?? [],
        write: (userId: string, agentIds: string[]) => {
          if (agentIds.length === 0) saved.delete(userId);
          else saved.set(userId, agentIds);
        },
      },
    };
  }
  const removed = (): boolean => useSecureChannelStore.getState().notEnrolled.has(AGENT);

  // The fact comes from an authenticated open result. A page that has opened
  // no connection yet must not show the computer as "Encrypted".
  it('is kept over a page load, and a failed handshake is not', async () => {
    const { saved, removedAgents } = savedRemovals();
    const { store } = install({ removedAgents });
    await resolveAgentSecurity(AGENT);
    await store.pinAgentKey(USER, AGENT, await agentKey());
    await resolveAgentSecurity(AGENT);

    noteSecureOutcome(AGENT, { kind: 'refused', error: 'device_not_enrolled' });
    for (let attempt = 0; attempt < 3; attempt += 1) {
      noteSecureOutcome(AGENT, { kind: 'handshakeFailed' });
    }
    expect(saved.get(USER)).toEqual([AGENT]);
    // An entry for a computer that this account does not pin means nothing.
    saved.set(USER, [AGENT, 'agent-9']);

    // The page loads again. The keys load; no connection has opened.
    install({ removedAgents });
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');

    expect(removed()).toBe(true);
    expect(useSecureChannelStore.getState().notEnrolled.has('agent-9')).toBe(false);
    expect(saved.get(USER)).toEqual([AGENT]);
    expect(useSecureChannelStore.getState().handshakeFailures.size).toBe(0);
  });

  it('is cleared when a connection opens, when the device enrols again, and when the keys are deleted', async () => {
    const { saved, removedAgents } = savedRemovals();
    const { store } = install({ removedAgents });
    await resolveAgentSecurity(AGENT);
    const key = await agentKey();
    await store.pinAgentKey(USER, AGENT, key);
    await resolveAgentSecurity(AGENT);
    const refuse = (): void => {
      noteSecureOutcome(AGENT, { kind: 'refused', error: 'device_not_enrolled' });
      expect(saved.get(USER)).toEqual([AGENT]);
    };

    refuse();
    noteSecureOutcome(AGENT, { kind: 'opened' });
    expect(removed()).toBe(false);
    expect(saved.has(USER)).toBe(false);

    refuse();
    const deviceKey = await store.deviceKey(USER);
    if (deviceKey === null) throw new Error('the device key is not stored');
    expect(await pinEnrolledAgent(USER, AGENT, key, deviceKey, false)).toBe('pinned');
    expect(removed()).toBe(false);
    expect(saved.has(USER)).toBe(false);

    refuse();
    deleteAccountKeys(USER);
    expect(saved.has(USER)).toBe(false);
  });
});

describe('a pin that changed', () => {
  function fakeBroadcast() {
    const posted: unknown[] = [];
    const broadcast: BroadcastLike = {
      postMessage: (message) => posted.push(message),
      onmessage: null,
      close: () => undefined,
    };
    return { broadcast, posted };
  }

  it('tells the connections of this tab and the other tabs after an enrolment', async () => {
    const { broadcast, posted } = fakeBroadcast();
    const { store } = install({ broadcast });
    await resolveAgentSecurity(AGENT);
    noteSecureOutcome(AGENT, { kind: 'refused', error: 'device_not_enrolled' });
    const changed: (string | null)[] = [];
    const stop = onAgentSecurityChange((agentId) => changed.push(agentId));
    const key = await agentKey();
    const deviceKey = await store.deviceKey(USER);
    if (deviceKey === null) throw new Error('the device key is not stored');

    expect(await pinEnrolledAgent(USER, AGENT, key, deviceKey, false)).toBe('pinned');
    stop();

    expect(changed).toEqual([AGENT]);
    expect(posted).toEqual([{ kind: 'pinned', userId: USER, agentId: AGENT }]);
    expect(await store.pinnedAgentKey(USER, AGENT)).toEqual(key);
    const state = useSecureChannelStore.getState();
    expect(state.pinned.get(AGENT)).toBe(await keyFingerprint(key));
    expect(state.notEnrolled.has(AGENT)).toBe(false);
  });

  it('is read from the key store when another tab reports it, never from the message', async () => {
    const { broadcast } = fakeBroadcast();
    const { otherTab } = install({ broadcast });
    await resolveAgentSecurity(AGENT);
    const changed: (string | null)[] = [];
    const stop = onAgentSecurityChange((agentId) => changed.push(agentId));
    const key = await agentKey();
    await otherTab.pinAgentKey(USER, AGENT, key);

    broadcast.onmessage?.({ data: { userId: USER, agentId: AGENT } });
    broadcast.onmessage?.({
      data: { kind: 'pinned', userId: USER, agentId: AGENT, key: 'ff'.repeat(32) },
    });
    await vi.waitFor(() => expect(changed).toEqual([AGENT]), { interval: 2 });
    stop();

    expect(useSecureChannelStore.getState().pinned.get(AGENT)).toBe(await keyFingerprint(key));
  });
});

describe('the approval ticket that this device holds for an agent', () => {
  const TICKET = 'dGlja2V0LW9uZQ';
  const APPROVER = 'Pixel 8';
  const THIRTY_DAYS_MS = 30 * 24 * 60 * 60 * 1000;

  /** A pinned agent, and the ticket that a device approval gave for it. */
  async function holding(over: Partial<SecureChannelRuntime> = {}) {
    const installed = install(over);
    // Sign-in makes the device key.
    await resolveAgentSecurity(AGENT);
    const key = await agentKey();
    await installed.store.pinAgentKey(USER, AGENT, key);
    const deviceKey = await installed.store.deviceKey(USER);
    if (deviceKey === null) throw new Error('the device key is not stored');
    expect(await holdApprovalTicket(USER, AGENT, key, deviceKey, TICKET, APPROVER)).toBe(true);
    return { ...installed, key, deviceKey };
  }

  /** The ticket that the next `requests` connection to the agent carries. */
  async function carried(): Promise<string | undefined> {
    const security = await resolveAgentSecurity(AGENT);
    if (security.mode !== 'secure') throw new Error(`unexpected mode ${security.mode}`);
    return security.approvalTicket;
  }

  const shown = (): string | undefined =>
    useSecureChannelStore.getState().approvalTickets.get(AGENT);

  const refused = (error: string, reason?: string): SecureSocketOutcome => ({
    kind: 'refused',
    error,
    ...(reason === undefined ? {} : { reason }),
  });

  it.each([
    ['the open result ok', { kind: 'opened' } as const],
    ['the open result approval_refused', refused('approval_refused', 'approver_not_enrolled')],
  ])('goes after %s of the connection that carried it', async (_name, outcome) => {
    const { store } = await holding();
    expect(await carried()).toBe(TICKET);

    noteSecureOutcome(AGENT, outcome, TICKET);

    expect(shown()).toBeUndefined();
    await vi.waitFor(async () => expect(await store.approvalTicket(USER, AGENT)).toBeNull(), {
      interval: 2,
    });
    expect(await carried()).toBeUndefined();
    // Also for a page that loads after it.
    install();
    expect(await carried()).toBeUndefined();
  });

  it.each([
    ['the open result device_not_enrolled of an agent that reads no tickets', refused('device_not_enrolled')],
    ['the open result browsers_refused', refused('browsers_refused')],
    ['the open result open_refused', refused('open_refused')],
    ['a failed handshake', { kind: 'handshakeFailed' } as const],
    ['a close code after the handshake, with no open result', { kind: 'handshakeDone' } as const],
  ])('stays after %s', async (_name, outcome) => {
    const { store } = await holding();

    noteSecureOutcome(AGENT, outcome, TICKET);
    await settle();

    expect((await store.approvalTicket(USER, AGENT))?.ticket).toBe(TICKET);
    expect(shown()).toBe(APPROVER);
    expect(await carried()).toBe(TICKET);
  });

  it('stays after the open result of a connection that did not carry it, and that connection cannot say "removed"', async () => {
    const { store } = await holding();

    noteSecureOutcome(AGENT, { kind: 'opened' });
    noteSecureOutcome(AGENT, refused('approval_refused', 'ticket_invalid'));
    noteSecureOutcome(AGENT, refused('device_not_enrolled'));
    await settle();

    expect((await store.approvalTicket(USER, AGENT))?.ticket).toBe(TICKET);
    expect(await carried()).toBe(TICKET);
    // The agent does not list this device before it took the ticket.
    expect(useSecureChannelStore.getState().notEnrolled.has(AGENT)).toBe(false);

    // Only the connection that carried the ticket can say that the agent did not read it.
    noteSecureOutcome(AGENT, refused('device_not_enrolled'), TICKET);
    expect(useSecureChannelStore.getState().notEnrolled.has(AGENT)).toBe(true);
  });

  it('keeps a newer ticket when the answer to the older one comes late', async () => {
    const { store, key, deviceKey } = await holding();
    const newer = 'dGlja2V0LXR3bw';
    expect(await holdApprovalTicket(USER, AGENT, key, deviceKey, newer, 'Pixel 9')).toBe(true);

    noteSecureOutcome(AGENT, { kind: 'opened' }, TICKET);

    await vi.waitFor(() => expect(shown()).toBe('Pixel 9'), { interval: 2 });
    expect((await store.approvalTicket(USER, AGENT))?.ticket).toBe(newer);
    expect(await carried()).toBe(newer);
  });

  it('is carried again after a page load, until it is 30 days old', async () => {
    const { store } = await holding();
    const storedAt = (await store.approvalTicket(USER, AGENT))?.storedAt;
    if (storedAt === undefined) throw new Error('the ticket is not stored');

    // The page loads again: the ticket comes from the key store.
    install();
    expect(await carried()).toBe(TICKET);
    expect(shown()).toBe(APPROVER);

    const clock = vi.spyOn(Date, 'now').mockReturnValue(storedAt + THIRTY_DAYS_MS - 1);
    expect(await carried()).toBe(TICKET);
    clock.mockReturnValue(storedAt + THIRTY_DAYS_MS);
    expect(await carried()).toBeUndefined();
    expect(shown()).toBeUndefined();
    clock.mockRestore();

    expect(await store.approvalTicket(USER, AGENT)).toBeNull();
  });

  it('goes when an enrolment replaces the pinned key of its agent', async () => {
    const { store, deviceKey } = await holding();

    expect(await pinEnrolledAgent(USER, AGENT, await agentKey(), deviceKey, true)).toBe('pinned');

    expect(shown()).toBeUndefined();
    expect(await store.approvalTicket(USER, AGENT)).toBeNull();
    expect(await carried()).toBeUndefined();
  });

  it('goes at the sign-out that deletes the keys, and does not come back with the same pin', async () => {
    const { store, session, key } = await holding();

    deleteAccountKeys(USER);
    session.userId = null;
    activateAccount(null);
    session.userId = USER;
    activateAccount(USER);

    expect(await resolveAgentSecurity(AGENT)).toEqual(NOT_ENROLLED);
    expect(await store.approvalTickets(USER)).toEqual(new Map());
    await store.pinAgentKey(USER, AGENT, key);
    expect(await carried()).toBeUndefined();
    expect(shown()).toBeUndefined();
  });

  it('leaves only the reason of a refusal outside the key store, and shows it again after a page load', async () => {
    const items = new Map<string, string>();
    const storage = {
      getItem: (name: string) => items.get(name) ?? null,
      setItem: (name: string, value: string) => {
        items.set(name, value);
      },
      removeItem: (name: string) => {
        items.delete(name);
      },
    };
    const facts = {
      approvalMarks: approvalMarksStore(storage),
      approvalRefusals: approvalMarksStore(storage, APPROVAL_REFUSALS_KEY),
    };
    const reason = (): string | undefined =>
      useSecureChannelStore.getState().approvalRefused.get(AGENT);
    const { store, key, deviceKey } = await holding(facts);

    noteSecureOutcome(AGENT, refused('approval_refused', 'device_removed_later'), TICKET);
    await vi.waitFor(async () => expect(await store.approvalTicket(USER, AGENT)).toBeNull(), {
      interval: 2,
    });

    expect(reason()).toBe('device_removed_later');
    expect([...items]).toEqual([
      [APPROVAL_REFUSALS_KEY, JSON.stringify([[USER, [[AGENT, 'device_removed_later']]]])],
    ]);

    // The page loads again. No connection has opened.
    install(facts);
    expect((await resolveAgentSecurity(AGENT)).mode).toBe('secure');
    expect(reason()).toBe('device_removed_later');

    // A reason that this client does not know reads as "the ticket is not valid".
    noteSecureOutcome(AGENT, refused('approval_refused', 'something_new'));
    expect(reason()).toBe('ticket_invalid');

    // A new approval takes the place of the refusal. Its ticket stays in the key store.
    expect(await holdApprovalTicket(USER, AGENT, key, deviceKey, TICKET, APPROVER)).toBe(true);
    expect(reason()).toBeUndefined();
    expect([...items]).toEqual([]);
  });
});