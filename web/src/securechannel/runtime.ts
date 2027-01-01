/**
 * The keys of the signed-in account and what each agent connection must use.
 *
 * PROTOCOL.md "Secure channel downgrade and pin rules" and "Secure channel
 * client rules" decide everything here:
 *
 * - An agent gets only secure connections, and only from an account that has a
 *   pinned key for it. With no pin, this device is not enrolled: it opens
 *   nothing, and the screens show the ways in.
 * - Keys that cannot be read, keys that are not loaded yet, no account, and an
 *   ID that is not valid also mean "open nothing", each with its own reason.
 * - Nothing from the relay deletes a key. Only `deleteAccountKeys` does, and
 *   only an account deletion that the user asked for here calls it. A sign-out
 *   keeps the keys for the next sign-in to that account.
 *
 * The module knows nothing about the session store. `install.ts` gives it the
 * account.
 */
import { create } from 'zustand';
import { isValidAgentId, isValidUserId } from '../protocol/ids';
import { keyFingerprint } from './keyFingerprint';
import type { DevicePin, HeldApprovalTicket, SecureChannelKeyStore } from './keyStore';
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
  /**
   * Agents that this device holds an approval ticket for, with the name of the
   * approving device. The ticket itself stays in the key store.
   */
  approvalTickets: ReadonlyMap<string, string>;
  /** Agents whose open result said `approval_refused`, with the reason. */
  approvalRefused: ReadonlyMap<string, ApprovalRefusalReason>;
  /** Handshakes that failed in a row, by agent ID. */
  handshakeFailures: ReadonlyMap<string, number>;
}

/** Why an agent refused the approval ticket of this device (PROTOCOL.md "Secure channel approval ticket"). */
export type ApprovalRefusalReason =
  | 'approver_not_enrolled'
  | 'approver_is_browser'
  | 'order_out_of_date'
  | 'device_removed_later'
  | 'ticket_invalid';

const APPROVAL_REFUSAL_REASONS: ReadonlySet<string> = new Set<ApprovalRefusalReason>([
  'approver_not_enrolled',
  'approver_is_browser',
  'order_out_of_date',
  'device_removed_later',
  'ticket_invalid',
]);

/** A reason that this client does not know reads as `ticket_invalid`. */
function approvalRefusalReason(reason: unknown): ApprovalRefusalReason {
  return typeof reason === 'string' && APPROVAL_REFUSAL_REASONS.has(reason)
    ? (reason as ApprovalRefusalReason)
    : 'ticket_invalid';
}

const EMPTY_STATE: SecureChannelState = {
  keys: 'loading',
  pinned: new Map(),
  pinnedElsewhere: new Set(),
  notEnrolled: new Set(),
  browsersRefused: new Set(),
  approvalPending: new Map(),
  approvalTickets: new Map(),
  approvalRefused: new Map(),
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

/**
 * One text for each agent, by account: for the approvals on the way, the name
 * of the approving device, and for the refused approvals, the reason.
 */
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
  /** Absent: the reasons of refused approvals live in memory, for this page only. */
  approvalRefusals?: ApprovalMarksStore | null;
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
  /** No account of this device has a pinned key for this agent. */
  | 'notEnrolled'
  /** The agent ID is not one that an agent can have. */
  | 'invalidAgent'
  /** The secure channel is not installed yet: the key state is unknown. */
  | 'notReady';

export type AgentSecurity =
  /** `approvalTicket`: the ticket that this device holds for the agent, for its `requests` connection. */
  | { mode: 'secure'; deviceKey: X25519KeyPair; agentKey: Bytes; approvalTicket?: string }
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

/** False only before `installSecureChannel`, and in a unit test of another layer. */
export function isSecureChannelInstalled(): boolean {
  return runtime !== null;
}
// Only the newest load of the keys may write the store.
let loadGeneration = 0;
// Deletions, the making of a device key and the writing of a pin run one
// after the other, so an account deletion never races a key back into the store.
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
 * A pin of another account that is gone was deleted in another tab, with that
 * account. It is forgotten. (A store that lost everything is found by the key
 * store itself, which then rejects every call.)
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
 * Show again what open results said before this page loaded, the approvals on
 * the way and the tickets that this device holds. Each holds only for an agent
 * that this account still pins.
 */
function restoreAgentFacts(
  active: SecureChannelRuntime,
  userId: string,
  pins: readonly DevicePin[],
  tickets: ReadonlyMap<string, HeldApprovalTicket>,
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
  const refusals = active.approvalRefusals ?? null;
  const storedRefusals = refusals?.read(userId) ?? [];
  const keptRefusals = storedRefusals.filter(([agentId]) => pinnedHere(agentId));
  if (keptRefusals.length !== storedRefusals.length) refusals?.write(userId, keptRefusals);
  useSecureChannelStore.setState({
    notEnrolled,
    browsersRefused,
    approvalPending: new Map(keptMarks),
    approvalTickets: approverNames(tickets, pinnedHere),
    approvalRefused: new Map(
      keptRefusals.map(([agentId, reason]) => [agentId, approvalRefusalReason(reason)]),
    ),
  });
}

function approverNames(
  tickets: ReadonlyMap<string, HeldApprovalTicket>,
  pinnedHere: (agentId: string) => boolean,
): Map<string, string> {
  const names = new Map<string, string>();
  for (const [agentId, held] of tickets) {
    if (pinnedHere(agentId)) names.set(agentId, held.approverName);
  }
  return names;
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
  // The new approval takes the place of one that the agent refused.
  setApprovalRefused(agentId, null);
}

function clearApprovalPending(agentId: string): void {
  const current = useSecureChannelStore.getState().approvalPending;
  if (!current.has(agentId)) return;
  const marks = new Map(current);
  marks.delete(agentId);
  writeApprovalMarks(marks);
}

/** Show that this device holds a ticket for the agent (`null`: no longer). The store holds the ticket. */
function showApprovalTicket(agentId: string, approverName: string | null): void {
  const current = useSecureChannelStore.getState().approvalTickets;
  if ((current.get(agentId) ?? null) === approverName) return;
  const approvalTickets = new Map(current);
  if (approverName === null) approvalTickets.delete(agentId);
  else approvalTickets.set(agentId, approverName);
  useSecureChannelStore.setState({ approvalTickets });
}

/** Set or clear the reason of a refused approval, and keep it over a page load. */
function setApprovalRefused(agentId: string, reason: ApprovalRefusalReason | null): void {
  const current = useSecureChannelStore.getState().approvalRefused;
  if ((current.get(agentId) ?? null) === reason) return;
  const approvalRefused = new Map(current);
  if (reason === null) approvalRefused.delete(agentId);
  else approvalRefused.set(agentId, reason);
  useSecureChannelStore.setState({ approvalRefused });
  if (account !== null) runtime?.approvalRefusals?.write(account.userId, [...approvalRefused]);
}

/** Whether this device holds an approval ticket for the agent. */
export function holdsApprovalTicket(agentId: string): boolean {
  return useSecureChannelStore.getState().approvalTickets.has(agentId);
}

/** Whether this device holds an approval ticket for any agent of the signed-in account. */
export function anyApprovalTicketHeld(): boolean {
  return useSecureChannelStore.getState().approvalTickets.size > 0;
}

/** Called each time the set of agents that this device holds a ticket for changes. */
export function onApprovalTicketsChange(listener: () => void): () => void {
  return useSecureChannelStore.subscribe((state, previous) => {
    if (state.approvalTickets !== previous.approvalTickets) listener();
  });
}

/**
 * The ticket to carry to this agent, read from the store only when this page
 * knows of one. `null` also when it went meanwhile: it is 30 days old, or
 * another tab brought it to the agent.
 */
async function heldApprovalTicket(
  store: SecureChannelKeyStore,
  userId: string,
  agentId: string,
): Promise<string | null> {
  if (!holdsApprovalTicket(agentId)) return null;
  let held: HeldApprovalTicket | null;
  try {
    held = await store.approvalTicket(userId, agentId);
  } catch {
    return null;
  }
  if (account?.userId !== userId) return null;
  if (held === null) showApprovalTicket(agentId, null);
  return held?.ticket ?? null;
}

/**
 * The connection that carried this ticket got the open result `ok` or
 * `approval_refused`: the ticket goes. Only that ticket is deleted, so one
 * that a new approval stored meanwhile stays, and shows again.
 */
function dropApprovalTicket(agentId: string, ticket: string): void {
  const store = runtime?.keyStore ?? null;
  const current = account;
  showApprovalTicket(agentId, null);
  if (store === null || current === null) return;
  const { userId } = current;
  void store
    .dropApprovalTicket(userId, agentId, ticket)
    .then(() => store.approvalTicket(userId, agentId))
    .then((held) => {
      if (held !== null && account === current) showApprovalTicket(agentId, held.approverName);
    })
    .catch(() => undefined);
}

let ticketCarrier: ((agentId: string) => Promise<void>) | null = null;

/**
 * Bind what opens the `requests` connection of an agent for its ticket. The
 * request transport gives it, so this module does not import the transport.
 */
export function setApprovalTicketCarrier(
  carrier: ((agentId: string) => Promise<void>) | null,
): void {
  ticketCarrier = carrier;
}

/**
 * Pairing order for an approval ticket: resolves when the `requests`
 * connection that carries the ticket of this agent opened or failed. A
 * connection of another purpose waits for it before it opens.
 */
export async function carryApprovalTicketFirst(agentId: string): Promise<void> {
  try {
    await ticketCarrier?.(agentId);
  } catch {
    // The connection that waited opens anyway, and gets the agent's own answer.
  }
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
    let tickets: Map<string, HeldApprovalTicket>;
    let deviceKey: X25519KeyPair | null = null;
    try {
      // A deletion that the user asked for and that did not finish comes
      // first: no key is made or used before it.
      if (!(await finishPendingDeletions(active))) return unreadable();
      const supported = await active.x25519Supported();
      pins = await store.devicePins();
      tickets = await store.approvalTickets(userId);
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
      if (newest()) restoreAgentFacts(active, userId, pins, tickets);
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
  if (account?.keys === keys) announce(null);
}

/**
 * The user deleted the account here: the device key and the pinned agent keys of
 * that account go. Nothing else calls this: not a sign-out, not an expired
 * session, not a close code, not a message from the server.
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
  active.approvalRefusals?.write(userId, []);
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
 * would show an enrolled browser as one with no access. It waits for the keys
 * of the account, so nothing goes out before the key state is known.
 */
export async function resolveAgentSecurity(agentId: string): Promise<AgentSecurity> {
  const active = runtime;
  if (active === null) return blocked('notReady');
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
  } else {
    setAgentPins(
      agentId,
      useSecureChannelStore.getState().pinned.get(agentId) ?? (await keyFingerprint(own.key)),
      false,
    );
  }
  // Before "not enrolled": this browser could not use an approval either.
  if (keys.kind === 'unsupported') return blocked('browserUnsupported');
  if (own === undefined) return blocked(pins.length > 0 ? 'otherAccount' : 'notEnrolled');
  const approvalTicket = await heldApprovalTicket(store, userId, agentId);
  return {
    mode: 'secure',
    deviceKey: keys.deviceKey,
    agentKey: own.key,
    ...(approvalTicket === null ? {} : { approvalTicket }),
  };
}

/**
 * The device key of the signed-in account, for the enrolment connection. It
 * only reads: sign-in and startup make the key, and an enrolment that finds
 * none fails. So an account deletion during an enrolment cannot bring a key back.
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
 * The agents that the prompt of a device without a key already named for the
 * signed-in account (PROTOCOL.md "Secure channel client rules"). `null` when
 * the keys are not loaded, cannot be read, or the read fails: then no prompt.
 */
export async function readAskedAgents(): Promise<{
  userId: string;
  asked: ReadonlySet<string>;
} | null> {
  const keys = await accountDeviceKey();
  if (keys.kind !== 'ready') return null;
  try {
    const asked = await keys.store.askedAgents(keys.userId);
    return signedInUserId() === keys.userId ? { userId: keys.userId, asked } : null;
  } catch {
    return null;
  }
}

/**
 * Add agents to that set, next to the keys of the account. `false` when the
 * account signed out or changed meanwhile, or the store refused the write.
 */
export async function markAgentsAsked(userId: string, agentIds: readonly string[]): Promise<boolean> {
  const active = runtime;
  if (active === null) return false;
  const keys = await accountDeviceKey();
  if (keys.kind !== 'ready' || keys.userId !== userId) return false;
  const stillThisAccount = accountGuard(active, userId);
  return queued(async () => {
    if (!stillThisAccount()) return false;
    try {
      await keys.store.addAskedAgents(
        userId,
        agentIds.filter((agentId) => isValidAgentId(agentId)),
        keys.deviceKey.publicKey,
      );
      return true;
    } catch {
      return false;
    }
  });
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

/** Whether the account is still the signed-in one, and the user deleted none of its keys since this call. */
function accountGuard(active: SecureChannelRuntime, userId: string): () => boolean {
  const epoch = deletionEpoch(userId);
  return () =>
    runtime === active &&
    account?.userId === userId &&
    active.userId() === userId &&
    deletionEpoch(userId) === epoch;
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
  const stillThisAccount = accountGuard(active, userId);
  const result = await queued(async () => {
    if (!stillThisAccount()) return 'signedOut' as const;
    try {
      // One transaction checks the device key and writes the pin, so a
      // deletion in another tab cannot leave a pin without its key.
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
    // The store deleted the ticket of the key that this pin replaced.
    if (replace) showApprovalTicket(agentId, null);
  }
  announce(agentId);
  post(active, { kind: 'pinned', userId, agentId });
  return 'pinned';
}

/**
 * Keep the approval ticket that a device approval gave for this agent, next
 * to its pin (PROTOCOL.md "Secure channel approval ticket"). `false` when the
 * account signed out or changed meanwhile, or the store refused the write:
 * then this device holds no ticket.
 */
export async function holdApprovalTicket(
  userId: string,
  agentId: string,
  agentKey: Bytes,
  deviceKey: X25519KeyPair,
  ticket: string,
  approverName: string,
): Promise<boolean> {
  const active = runtime;
  if (active === null || active.keyStore === null || !isValidAgentId(agentId)) return false;
  const store = active.keyStore;
  const stillThisAccount = accountGuard(active, userId);
  const held = await queued(async () => {
    if (!stillThisAccount()) return false;
    try {
      await store.holdApprovalTicket(userId, agentId, agentKey, deviceKey.publicKey, {
        ticket,
        approverName,
        storedAt: Date.now(),
      });
      return true;
    } catch {
      return false;
    }
  });
  if (!held) return false;
  if (stillThisAccount()) {
    // What an older open result said about this device is out of date.
    clearAgentFaults(agentId);
    showApprovalTicket(agentId, approverName);
  }
  announce(agentId);
  post(active, { kind: 'pinned', userId, agentId });
  return true;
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
  setApprovalRefused(agentId, null);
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
 *
 * `carriedTicket` is the approval ticket in the open request of this
 * connection. Only the open results `ok` and `approval_refused` of such a
 * connection delete the ticket. Every other outcome keeps it.
 */
export function noteSecureOutcome(
  agentId: string,
  outcome: SecureSocketOutcome,
  carriedTicket?: string,
): void {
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
      if (outcome.error === 'approval_refused') {
        if (carriedTicket !== undefined) dropApprovalTicket(agentId, carriedTicket);
        setApprovalRefused(agentId, approvalRefusalReason(outcome.reason));
      } else if (outcome.error === 'device_not_enrolled') {
        // While a ticket is held, the agent does not list this device yet.
        // Only the connection that carried the ticket can say that the agent
        // did not read it.
        if (carriedTicket === undefined && state.approvalTickets.has(agentId)) break;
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
      setApprovalRefused(agentId, null);
      clearApprovalPending(agentId);
      if (carriedTicket !== undefined) dropApprovalTicket(agentId, carriedTicket);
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
      // The other tab stored a ticket, or its pin replaced the key of one.
      const tickets = await store.approvalTickets(current.userId);
      if (account !== current) return;
      for (const agentId of useSecureChannelStore.getState().approvalTickets.keys()) {
        if (!tickets.has(agentId)) showApprovalTicket(agentId, null);
      }
      for (const [agentId, held] of tickets) showApprovalTicket(agentId, held.approverName);
    }
  } catch {
    markUnreadable(current.userId);
  }
  if (changedAgentId !== null) clearAgentFaults(changedAgentId);
  announce(changedAgentId);
}
