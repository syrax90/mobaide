/**
 * The keys of the signed-in account and what each agent connection must use.
 *
 * PROTOCOL.md "Secure channel downgrade and pin rules" and "Secure channel
 * client rules" decide everything here:
 *
 * - An agent with a pinned key gets only secure connections.
 * - "May this device use plaintext for this agent" is a question about the
 *   device, not about the account. The relay names the account at sign-in, so
 *   a pin under any account of this device forbids plaintext for that agent.
 * - Keys that cannot be read, keys that are not loaded yet, no account, and an
 *   ID that is not valid all mean "open nothing". None of them means "no pin".
 * - Nothing from the relay deletes a key. Only `deleteAccountKeys` does, and
 *   only the user's own sign-out or account deletion calls it.
 *
 * The module knows nothing about the session store. `install.ts` gives it the
 * account, so the session store can call `deleteAccountKeys` without an import
 * cycle.
 */
import { create } from 'zustand';
import { isValidAgentId, isValidUserId } from '../protocol/ids';
import { keyFingerprint } from './keyFingerprint';
import type { DevicePin, SecureChannelKeyStore } from './keyStore';
import type { Bytes, X25519KeyPair } from './noiseIk';
import type { SecureSocketOutcome } from './secureSocket';

/** The handshake failed this many times in a row: the agent's key may have changed. */
export const KEY_CHANGED_AFTER_FAILURES = 3;

export type KeysStatus =
  /** No account, or its keys are still loading. */
  | 'loading'
  | 'ready'
  /** The key store gave an error, or lost a key. Not the same as "no key". */
  | 'unreadable'
  /** This browser has no X25519 in Web Crypto. */
  | 'unsupported';

export interface SecureChannelState {
  keys: KeysStatus;
  /** Agent ID to the fingerprint of the key that this account pinned. */
  pinned: ReadonlyMap<string, string>;
  /** Agents that only another account of this device pinned. */
  pinnedElsewhere: ReadonlySet<string>;
  /** Agents whose open result said `device_not_enrolled`. */
  notEnrolled: ReadonlySet<string>;
  /** Agents whose open result said `browsers_refused`. */
  browsersRefused: ReadonlySet<string>;
  /**
   * Agents that a device approval gave with the order `queued`, with the name
   * of the approving device. Until the first open result `ok`, a
   * `device_not_enrolled` means that the order has not arrived yet.
   */
  approvalPending: ReadonlyMap<string, string>;
  /** Handshakes that failed in a row, by agent ID. */
  handshakeFailures: ReadonlyMap<string, number>;
}

const EMPTY_STATE: SecureChannelState = {
  keys: 'loading',
  pinned: new Map(),
  pinnedElsewhere: new Set(),
  notEnrolled: new Set(),
  browsersRefused: new Set(),
  approvalPending: new Map(),
  handshakeFailures: new Map(),
};

export const useSecureChannelStore = create<SecureChannelState>()(() => EMPTY_STATE);

/**
 * The accounts whose keys must still be deleted. It lives outside the key
 * store, so a deletion that the store refused is finished at the next start,
 * before any key is made or used.
 */
export interface DeletionMarkers {
  read(): string[];
  write(userIds: string[]): void;
}

/**
 * The agents whose open result said `device_not_enrolled`, by account. The
 * fact comes from inside the channel, so it is kept over a page load: a page
 * that has opened no connection yet must not show such a computer as
 * "Encrypted". It holds agent IDs only, no key and no secret.
 */
export interface RemovedAgentsStore {
  read(userId: string): string[];
  write(userId: string, agentIds: string[]): void;
}

/** The approvals on the way, by account: agent ID and the name of the approving device. */
export interface ApprovalMarksStore {
  read(userId: string): [string, string][];
  write(userId: string, marks: [string, string][]): void;
}

/** The orders that wait for their agents, by account. */
export interface AccountOrderQueue {
  clear(userId: string): void;
}

export interface SecureChannelRuntime {
  /** `null` when the browser has no usable IndexedDB: the keys cannot be read. */
  keyStore: SecureChannelKeyStore | null;
  userId: () => string | null;
  x25519Supported: () => Promise<boolean>;
  /** Tells the other tabs of this browser profile that the pins changed. */
  broadcast?: BroadcastLike | null;
  /** Absent: the markers live in memory, for this page only. */
  deletionMarkers?: DeletionMarkers | null;
  /** Asks the browser to keep the storage of this site. Best effort. */
  persistStorage?: () => void;
  /** Absent: "removed" lives in memory, for this page only. */
  removedAgents?: RemovedAgentsStore | null;
  /** Absent: "does not accept browsers" lives in memory, for this page only. */
  browsersRefusedAgents?: RemovedAgentsStore | null;
  /** Absent: the approvals on the way live in memory, for this page only. */
  approvalMarks?: ApprovalMarksStore | null;
  /** Deleted together with the keys of an account. */
  orderQueue?: AccountOrderQueue | null;
}

export interface BroadcastLike {
  postMessage(message: unknown): void;
  onmessage: ((event: { data: unknown }) => void) | null;
  close(): void;
}

export type BlockedReason =
  | 'keysUnreadable'
  | 'browserUnsupported'
  | 'signedOut'
  /** Another account of this device pinned a key for this agent. */
  | 'otherAccount'
  /** The agent ID is not one that an agent can have. */
  | 'invalidAgent'
  /** The secure channel is not installed yet: the key state is unknown. */
  | 'notReady';

export type AgentSecurity =
  | { mode: 'plaintext' }
  | { mode: 'secure'; deviceKey: X25519KeyPair; agentKey: Bytes }
  | { mode: 'blocked'; reason: BlockedReason };

type AccountKeys =
  | { kind: 'ready'; deviceKey: X25519KeyPair }
  | { kind: 'unsupported' }
  | { kind: 'unreadable' };

interface Account {
  userId: string;
  keys: Promise<AccountKeys>;
}

let runtime: SecureChannelRuntime | null = null;
let account: Account | null = null;
// Only the newest load of the keys may write the store.
let loadGeneration = 0;
// Deletions, the making of a device key and the writing of a pin run one
// after the other, so a sign-out never races a key back into the store.
let keyOps: Promise<unknown> = Promise.resolve();
// Moves when the user deletes the keys of an account. Work that started
// before must not write a key of that account after.
const deletionEpochs = new Map<string, number>();
// What this page saw in the store: agent ID to the accounts that pinned it,
// and the accounts with a device key. A key that was here and is gone, and
// that the user did not delete, was lost: the answer is then "cannot read",
// never "no key".
const seenPins = new Map<string, Set<string>>();
const seenDeviceKeys = new Set<string>();
let memoryMarkers: string[] = [];

const changeListeners = new Set<(agentId: string | null) => void>();

interface Gate {
  holders: number;
  opened: Promise<void>;
  open: () => void;
}
const enrolmentGates = new Map<string, Gate>();

export function installSecureChannelRuntime(next: SecureChannelRuntime | null): void {
  const previous = runtime?.broadcast ?? null;
  if (previous !== null) {
    previous.onmessage = null;
    previous.close();
  }
  runtime = next;
  account = null;
  loadGeneration += 1;
  keyOps = Promise.resolve();
  deletionEpochs.clear();
  seenPins.clear();
  seenDeviceKeys.clear();
  memoryMarkers = [];
  useSecureChannelStore.setState(EMPTY_STATE);
  const broadcast = next?.broadcast ?? null;
  if (broadcast !== null) {
    broadcast.onmessage = (event) => {
      void changedElsewhere(event.data);
    };
  }
}

export function secureChannelRuntime(): SecureChannelRuntime | null {
  return runtime;
}

/**
 * Subscribe to "the security of this agent changed": a pin was added or
 * replaced, the keys became readable, or the account changed (`null`: every
 * agent). A connection that listens opens again with the new answer.
 */
export function onAgentSecurityChange(listener: (agentId: string | null) => void): () => void {
  changeListeners.add(listener);
  return () => {
    changeListeners.delete(listener);
  };
}

function announce(agentId: string | null): void {
  for (const listener of [...changeListeners]) listener(agentId);
}

function queued<T>(work: () => Promise<T>): Promise<T> {
  const result = keyOps.then(work, work);
  keyOps = result.catch(() => undefined);
  return result;
}

function deletionEpoch(userId: string): number {
  return deletionEpochs.get(userId) ?? 0;
}

function readMarkers(active: SecureChannelRuntime): string[] {
  const markers = active.deletionMarkers ?? null;
  if (markers === null) return memoryMarkers;
  // The memory copy covers a browser that refuses the write.
  return [...new Set([...markers.read(), ...memoryMarkers])];
}

function writeMarkers(active: SecureChannelRuntime, userIds: string[]): void {
  memoryMarkers = userIds;
  active.deletionMarkers?.write(userIds);
}

/** Delete the keys of one account and check that they are gone. */
async function finishDeletion(active: SecureChannelRuntime, userId: string): Promise<boolean> {
  const store = active.keyStore;
  if (store === null) return false;
  try {
    await store.deleteAccount(userId);
    if (await store.hasAccountKeys(userId)) return false;
  } catch {
    return false;
  }
  writeMarkers(
    active,
    readMarkers(active).filter((pending) => pending !== userId),
  );
  return true;
}

async function finishPendingDeletions(active: SecureChannelRuntime): Promise<boolean> {
  for (const userId of readMarkers(active)) {
    if (!(await finishDeletion(active, userId))) return false;
  }
  return true;
}

function rememberPins(pins: readonly DevicePin[]): void {
  for (const pin of pins) {
    const owners = seenPins.get(pin.agentId) ?? new Set<string>();
    owners.add(pin.userId);
    seenPins.set(pin.agentId, owners);
  }
}

function forgetAccount(userId: string): void {
  seenDeviceKeys.delete(userId);
  for (const [agentId, owners] of [...seenPins]) {
    owners.delete(userId);
    if (owners.size === 0) seenPins.delete(agentId);
  }
}

/**
 * Whether a pin of this account, which this page saw, is gone from the store.
 * Nothing but `deleteAccountKeys` removes a pin of the signed-in account, and
 * that forgets it here first, so "gone" means that the store lost it.
 *
 * A pin of another account that is gone was deleted by that account's
 * sign-out in another tab. It is forgotten. (A store that lost everything is
 * found by the key store itself, which then rejects every call.)
 */
function lostPin(pins: readonly DevicePin[], agentId: string | null, userId: string): boolean {
  let lost = false;
  for (const [seenAgentId, owners] of [...seenPins]) {
    if (agentId !== null && seenAgentId !== agentId) continue;
    for (const owner of [...owners]) {
      if (pins.some((pin) => pin.agentId === seenAgentId && pin.userId === owner)) continue;
      if (owner === userId) lost = true;
      else owners.delete(owner);
    }
    if (owners.size === 0) seenPins.delete(seenAgentId);
  }
  return lost;
}

/** Show the pins of the device as the signed-in account sees them. */
async function showPins(userId: string, pins: readonly DevicePin[], keys: KeysStatus | null): Promise<void> {
  const pinned = new Map<string, string>();
  const elsewhere = new Set<string>();
  for (const pin of pins) {
    if (pin.userId === userId) pinned.set(pin.agentId, await keyFingerprint(pin.key));
  }
  for (const pin of pins) {
    if (pin.userId !== userId && !pinned.has(pin.agentId)) elsewhere.add(pin.agentId);
  }
  if (account?.userId !== userId) return;
  useSecureChannelStore.setState({
    pinned,
    pinnedElsewhere: elsewhere,
    ...(keys === null ? {} : { keys }),
  });
}

function restoreAgentIds(
  store: RemovedAgentsStore | null,
  userId: string,
  pinnedHere: (agentId: string) => boolean,
): Set<string> {
  if (store === null) return new Set();
  const stored = store.read(userId);
  const kept = stored.filter(pinnedHere);
  if (kept.length !== stored.length) store.write(userId, kept);
  return new Set(kept);
}

/**
 * Show again what open results said before this page loaded, and the
 * approvals on the way. Each holds only for an agent that this account still
 * pins.
 */
function restoreAgentFacts(
  active: SecureChannelRuntime,
  userId: string,
  pins: readonly DevicePin[],
): void {
  if (account?.userId !== userId) return;
  const pinnedHere = (agentId: string): boolean =>
    pins.some((pin) => pin.userId === userId && pin.agentId === agentId);
  const notEnrolled = restoreAgentIds(active.removedAgents ?? null, userId, pinnedHere);
  const browsersRefused = restoreAgentIds(
    active.browsersRefusedAgents ?? null,
    userId,
    pinnedHere,
  );
  const marks = active.approvalMarks ?? null;
  const storedMarks = marks?.read(userId) ?? [];
  const keptMarks = storedMarks.filter(([agentId]) => pinnedHere(agentId));
  if (keptMarks.length !== storedMarks.length) marks?.write(userId, keptMarks);
  useSecureChannelStore.setState({
    notEnrolled,
    browsersRefused,
    approvalPending: new Map(keptMarks),
  });
}

/** Set or clear one fact from an open result, and keep it over a page load. */
function setAgentFact(
  field: 'notEnrolled' | 'browsersRefused',
  store: RemovedAgentsStore | null | undefined,
  agentId: string,
  on: boolean,
): void {
  const current = useSecureChannelStore.getState()[field];
  if (current.has(agentId) === on) return;
  const next = new Set(current);
  if (on) next.add(agentId);
  else next.delete(agentId);
  useSecureChannelStore.setState(
    field === 'notEnrolled' ? { notEnrolled: next } : { browsersRefused: next },
  );
  if (account !== null) store?.write(account.userId, [...next]);
}

/** Set or clear "this device was removed from this computer", and keep it over a page load. */
function setRemoved(agentId: string, removed: boolean): void {
  setAgentFact('notEnrolled', runtime?.removedAgents, agentId, removed);
}

/** Set or clear "this computer does not accept browsers", and keep it over a page load. */
function setBrowsersRefused(agentId: string, refused: boolean): void {
  setAgentFact('browsersRefused', runtime?.browsersRefusedAgents, agentId, refused);
}

function writeApprovalMarks(marks: ReadonlyMap<string, string>): void {
  useSecureChannelStore.setState({ approvalPending: marks });
  if (account !== null) runtime?.approvalMarks?.write(account.userId, [...marks]);
}

/**
 * A device approval gave this agent with the order `queued`: the agent may not
 * list this device yet. Kept until the first open result `ok` from it.
 */
export function markApprovalPending(agentId: string, approverName: string): void {
  if (runtime === null || account === null || !isValidAgentId(agentId)) return;
  const marks = new Map(useSecureChannelStore.getState().approvalPending);
  marks.set(agentId, approverName);
  writeApprovalMarks(marks);
}

function clearApprovalPending(agentId: string): void {
  const current = useSecureChannelStore.getState().approvalPending;
  if (!current.has(agentId)) return;
  const marks = new Map(current);
  marks.delete(agentId);
  writeApprovalMarks(marks);
}

/** The signed-in account whose keys this page uses, or `null`. */
export function signedInUserId(): string | null {
  const active = runtime;
  if (active === null || account === null || active.userId() !== account.userId) return null;
  return account.userId;
}

async function loadAccountKeys(active: SecureChannelRuntime, userId: string): Promise<AccountKeys> {
  loadGeneration += 1;
  const generation = loadGeneration;
  const newest = (): boolean => generation === loadGeneration && runtime === active;
  const epoch = deletionEpoch(userId);
  const unreadable = (): AccountKeys => {
    if (newest()) useSecureChannelStore.setState({ keys: 'unreadable' });
    return { kind: 'unreadable' };
  };
  return queued(async () => {
    const store = active.keyStore;
    if (store === null) return unreadable();
    let pins: DevicePin[];
    let deviceKey: X25519KeyPair | null = null;
    try {
      // A deletion that the user asked for and that did not finish comes
      // first: no key is made or used before it.
      if (!(await finishPendingDeletions(active))) return unreadable();
      const supported = await active.x25519Supported();
      pins = await store.devicePins();
      if (lostPin(pins, null, userId)) return unreadable();
      const existing = await store.deviceKey(userId);
      if (existing !== null) {
        deviceKey = supported ? existing : null;
      } else if (seenDeviceKeys.has(userId)) {
        // The key was here on this page and nobody deleted it. No new key
        // takes the place of one that the store cannot give back.
        return unreadable();
      } else if (supported) {
        // The account changed, or the user signed out, while this ran.
        if (!newest() || deletionEpoch(userId) !== epoch) return { kind: 'unreadable' };
        // Sign-in and startup are the only places that make the key.
        deviceKey = await store.getOrCreateDeviceKey(userId);
      }
    } catch {
      return unreadable();
    }
    rememberPins(pins);
    if (deviceKey !== null) seenDeviceKeys.add(userId);
    if (newest()) {
      await showPins(userId, pins, deviceKey === null ? 'unsupported' : 'ready');
      if (newest()) restoreAgentFacts(active, userId, pins);
    }
    return deviceKey === null ? { kind: 'unsupported' } : { kind: 'ready', deviceKey };
  });
}

/** The account changed. `null` is "signed out". */
export function activateAccount(userId: string | null): void {
  const active = runtime;
  if (active === null) return;
  const next = isValidUserId(userId) ? userId : null;
  if (account?.userId === next || (account === null && next === null)) return;
  useSecureChannelStore.setState(EMPTY_STATE);
  if (next === null) {
    loadGeneration += 1;
    account = null;
  } else {
    account = { userId: next, keys: loadAccountKeys(active, next) };
  }
  announce(null);
}

function currentAccount(active: SecureChannelRuntime): Account | null {
  const userId = active.userId();
  if (!isValidUserId(userId)) return null;
  if (account?.userId !== userId) activateAccount(userId);
  return account;
}

/** The "Try again" action of the state "cannot read the keys". */
export async function reloadAccountKeys(): Promise<void> {
  const active = runtime;
  if (active === null || account === null) return;
  const { userId } = account;
  useSecureChannelStore.setState({ keys: 'loading' });
  const keys = loadAccountKeys(active, userId);
  account = { userId, keys };
  await keys;
  if (account.keys === keys) announce(null);
}

/**
 * The user signed out here, or deleted the account here: the device key and
 * the pinned agent keys of that account go. Nothing else calls this: not an
 * expired session, not a close code, not a message from the server.
 *
 * The marker is written first and removed only after a read showed that the
 * keys are gone, so a deletion that fails is finished at the next start.
 */
export function deleteAccountKeys(userId: string): void {
  const active = runtime;
  if (active === null) return;
  deletionEpochs.set(userId, deletionEpoch(userId) + 1);
  forgetAccount(userId);
  active.removedAgents?.write(userId, []);
  active.browsersRefusedAgents?.write(userId, []);
  active.approvalMarks?.write(userId, []);
  active.orderQueue?.clear(userId);
  writeMarkers(active, [...new Set([...readMarkers(active), userId])]);
  void queued(() => finishDeletion(active, userId));
  post(active, { kind: 'deleted', userId });
}

function markUnreadable(userId: string): void {
  if (account?.userId !== userId) return;
  loadGeneration += 1;
  account = { userId, keys: Promise.resolve({ kind: 'unreadable' }) };
  useSecureChannelStore.setState({ keys: 'unreadable' });
}

function setAgentPins(agentId: string, fingerprint: string | null, elsewhere: boolean): void {
  const state = useSecureChannelStore.getState();
  if ((state.pinned.get(agentId) ?? null) !== fingerprint) {
    const pinned = new Map(state.pinned);
    if (fingerprint === null) pinned.delete(agentId);
    else pinned.set(agentId, fingerprint);
    useSecureChannelStore.setState({ pinned });
  }
  if (state.pinnedElsewhere.has(agentId) !== elsewhere) {
    const pinnedElsewhere = new Set(state.pinnedElsewhere);
    if (elsewhere) pinnedElsewhere.add(agentId);
    else pinnedElsewhere.delete(agentId);
    useSecureChannelStore.setState({ pinnedElsewhere });
  }
}

function blocked(reason: BlockedReason): AgentSecurity {
  return { mode: 'blocked', reason };
}

/**
 * What a new connection to this agent must use. Read from the key store on
 * every call: the store is shared with the other tabs, and a stale "no pin"
 * would be a plaintext connection to a pinned agent. It waits for the keys of
 * the account, so nothing goes out before the key state is known.
 */
export async function resolveAgentSecurity(agentId: string): Promise<AgentSecurity> {
  const active = runtime;
  if (active === null) {
    // A unit test of another layer runs with no secure channel. In the app
    // "not installed" is an unknown key state, and that opens nothing.
    return import.meta.env.MODE === 'test' ? { mode: 'plaintext' } : blocked('notReady');
  }
  if (!isValidAgentId(agentId)) return blocked('invalidAgent');
  const current = currentAccount(active);
  if (current === null) return blocked('signedOut');
  const { userId } = current;
  // Pairing order: the enrolment connection completes before any other
  // connection to that agent opens.
  await enrolmentGates.get(agentId)?.opened;
  const keys = await (account?.userId === userId ? account.keys : current.keys);
  const store = active.keyStore;
  if (keys.kind === 'unreadable' || store === null) return blocked('keysUnreadable');
  let pins: DevicePin[];
  try {
    pins = await store.pinsForAgent(agentId);
  } catch {
    markUnreadable(userId);
    return blocked('keysUnreadable');
  }
  if (runtime !== active || active.userId() !== userId || account?.userId !== userId) {
    return blocked('signedOut');
  }
  if (lostPin(pins, agentId, userId)) {
    markUnreadable(userId);
    return blocked('keysUnreadable');
  }
  rememberPins(pins);
  const own = pins.find((pin) => pin.userId === userId);
  if (own === undefined) {
    setAgentPins(agentId, null, pins.length > 0);
    return pins.length > 0 ? blocked('otherAccount') : { mode: 'plaintext' };
  }
  setAgentPins(
    agentId,
    useSecureChannelStore.getState().pinned.get(agentId) ?? (await keyFingerprint(own.key)),
    false,
  );
  if (keys.kind === 'unsupported') return blocked('browserUnsupported');
  return { mode: 'secure', deviceKey: keys.deviceKey, agentKey: own.key };
}

/**
 * The device key of the signed-in account, for the enrolment connection. It
 * only reads: sign-in and startup make the key, and an enrolment that finds
 * none fails. So a sign-out during an enrolment cannot bring a key back.
 */
export async function accountDeviceKey(): Promise<
  | { kind: 'ready'; userId: string; deviceKey: X25519KeyPair; store: SecureChannelKeyStore }
  | { kind: 'unavailable'; reason: 'signedOut' | 'browserUnsupported' | 'keysUnreadable' }
> {
  const active = runtime;
  if (active === null) return { kind: 'unavailable', reason: 'keysUnreadable' };
  const current = account;
  if (current === null || active.userId() !== current.userId) {
    return { kind: 'unavailable', reason: 'signedOut' };
  }
  const keys = await current.keys;
  if (account !== current) return { kind: 'unavailable', reason: 'signedOut' };
  if (keys.kind === 'unsupported') return { kind: 'unavailable', reason: 'browserUnsupported' };
  if (keys.kind === 'unreadable' || active.keyStore === null) {
    return { kind: 'unavailable', reason: 'keysUnreadable' };
  }
  return { kind: 'ready', userId: current.userId, deviceKey: keys.deviceKey, store: active.keyStore };
}

/**
 * Hold every other connection to an agent until its enrolment connection is
 * complete. Returns the release; call it exactly once.
 */
export function holdAgentConnections(agentId: string): () => void {
  let gate = enrolmentGates.get(agentId);
  if (gate === undefined) {
    let open: () => void = () => undefined;
    const opened = new Promise<void>((resolve) => {
      open = resolve;
    });
    gate = { holders: 0, opened, open };
    enrolmentGates.set(agentId, gate);
  }
  gate.holders += 1;
  const held = gate;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    held.holders -= 1;
    if (held.holders > 0) return;
    if (enrolmentGates.get(agentId) === held) enrolmentGates.delete(agentId);
    held.open();
  };
}

/**
 * Pin the agent key after the open result `ok` of the enrolment connection.
 * Nothing is pinned when the account signed out or changed meanwhile
 * (`signedOut`), or when its device key is gone or the store refused the
 * write (`failed`).
 */
export async function pinEnrolledAgent(
  userId: string,
  agentId: string,
  key: Bytes,
  deviceKey: X25519KeyPair,
  replace: boolean,
): Promise<'pinned' | 'signedOut' | 'failed'> {
  const active = runtime;
  if (active === null || active.keyStore === null || !isValidAgentId(agentId)) return 'failed';
  const store = active.keyStore;
  const epoch = deletionEpoch(userId);
  const stillThisAccount = (): boolean =>
    runtime === active &&
    account?.userId === userId &&
    active.userId() === userId &&
    deletionEpoch(userId) === epoch;
  const result = await queued(async () => {
    if (!stillThisAccount()) return 'signedOut' as const;
    try {
      // One transaction checks the device key and writes the pin, so a
      // sign-out in another tab cannot leave a pin without its key.
      await store.pinAgentKeyForDevice(userId, agentId, key, deviceKey.publicKey, replace);
      return 'pinned' as const;
    } catch {
      return 'failed' as const;
    }
  });
  if (result !== 'pinned') return result;
  rememberPins([{ userId, agentId, key }]);
  active.persistStorage?.();
  if (stillThisAccount()) {
    setAgentPins(agentId, await keyFingerprint(key), false);
    clearAgentFaults(agentId);
  }
  announce(agentId);
  post(active, { kind: 'pinned', userId, agentId });
  return 'pinned';
}

/**
 * A device approval just gave this agent with the order `sent`: what an older
 * open result said about this device is out of date.
 */
export function forgetAgentFaults(agentId: string): void {
  if (runtime === null || account === null || !isValidAgentId(agentId)) return;
  clearAgentFaults(agentId);
  announce(agentId);
}

function clearAgentFaults(agentId: string): void {
  setRemoved(agentId, false);
  setBrowsersRefused(agentId, false);
  const state = useSecureChannelStore.getState();
  if (state.handshakeFailures.has(agentId)) {
    const handshakeFailures = new Map(state.handshakeFailures);
    handshakeFailures.delete(agentId);
    useSecureChannelStore.setState({ handshakeFailures });
  }
}

/**
 * What a connection to a pinned agent learned. Only an open result makes
 * "not enrolled" a fact; a close code never comes here as one.
 */
export function noteSecureOutcome(agentId: string, outcome: SecureSocketOutcome): void {
  if (runtime === null || account === null) return;
  const state = useSecureChannelStore.getState();
  switch (outcome.kind) {
    case 'handshakeFailed': {
      const handshakeFailures = new Map(state.handshakeFailures);
      handshakeFailures.set(agentId, (state.handshakeFailures.get(agentId) ?? 0) + 1);
      useSecureChannelStore.setState({ handshakeFailures });
      break;
    }
    case 'handshakeDone':
      if (state.handshakeFailures.has(agentId)) {
        const handshakeFailures = new Map(state.handshakeFailures);
        handshakeFailures.delete(agentId);
        useSecureChannelStore.setState({ handshakeFailures });
      }
      break;
    // "Removed" is a fact from an open result, so it is kept over a page
    // load. A failed handshake is only a hint: it lives in memory alone.
    case 'refused':
      if (outcome.error === 'device_not_enrolled') {
        setRemoved(agentId, true);
        setBrowsersRefused(agentId, false);
      } else if (outcome.error === 'browsers_refused') {
        setBrowsersRefused(agentId, true);
        setRemoved(agentId, false);
      }
      break;
    case 'opened':
      // The agent lists this device: an approval on the way has arrived.
      setRemoved(agentId, false);
      setBrowsersRefused(agentId, false);
      clearApprovalPending(agentId);
      break;
  }
}

/** What one tab tells the others. It comes from this browser, never from the relay. */
type ChangeMessage =
  | { kind: 'pinned'; userId: string; agentId: string }
  | { kind: 'deleted'; userId: string };

function post(active: SecureChannelRuntime, message: ChangeMessage): void {
  try {
    active.broadcast?.postMessage(message);
  } catch {
    // The other tabs read the key store again at their next connection.
  }
}

async function changedElsewhere(data: unknown): Promise<void> {
  const active = runtime;
  if (active === null || typeof data !== 'object' || data === null) return;
  const message = data as { kind?: unknown; userId?: unknown; agentId?: unknown };
  if (!isValidUserId(message.userId)) return;
  let changedAgentId: string | null = null;
  if (message.kind === 'deleted') {
    // The user deleted these keys in the other tab: here they are not "lost".
    forgetAccount(message.userId);
  } else if (message.kind === 'pinned' && isValidAgentId(message.agentId)) {
    changedAgentId = message.agentId;
  } else {
    return;
  }
  const current = account;
  const store = active.keyStore;
  if (current === null || store === null) return;
  // A pin of any account changes the answer for that agent in this tab too.
  try {
    const pins = await store.devicePins();
    if (account !== current) return;
    if (lostPin(pins, null, current.userId)) {
      markUnreadable(current.userId);
    } else {
      rememberPins(pins);
      await showPins(current.userId, pins, null);
    }
  } catch {
    markUnreadable(current.userId);
  }
  if (changedAgentId !== null) clearAgentFaults(changedAgentId);
  announce(changedAgentId);
}
