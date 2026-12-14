/**
 * Strict mode as a device without a pin sees it (PROTOCOL.md "Secure channel
 * strict mode", Clients).
 *
 * An agent in strict mode serves only the secure connections of enrolled
 * devices. For such an agent the relay closes each plaintext WebSocket with
 * `4026` and answers each proxy call with `403` `secure_channel_required`.
 * Both are hints from the relay: they select text and a wait, never a route,
 * and never a sign-out or a key change. A pinned agent never takes the
 * plaintext route, so for it they mean nothing here.
 *
 * After such an answer this device tries a plaintext connection to that agent
 * at most once in 30 seconds, for every connection and call together. Traffic
 * from the agent on a plaintext route, or a pin, ends the wait.
 *
 * The agent list also carries the mode that the relay stored, also for an
 * agent that is offline (The list hint). While it says strict mode, this
 * device opens no plaintext connection and sends no plaintext call to that
 * agent, with no try every 30 seconds. With `false`, or no value from an
 * older relay, the answers above decide again. When the value goes from
 * `true` to `false`, the agent left strict mode: its refusals are over.
 */
import {
  QueryObserver,
  hashKey,
  type QueryClient,
  type QueryObserverOptions,
} from '@tanstack/react-query';
import { create } from 'zustand';
import { listAgents, type Agent } from '../api/agentRepository';
import { queryKeys, wsBackedQueryOptions } from '../lib/queryKeys';
import { onAgentSecurityChange, useSecureChannelStore } from './runtime';

/** The `detail` of the relay's `403` on the proxy route. */
export const SECURE_CHANNEL_REQUIRED_DETAIL = 'secure_channel_required';

/** At most one plaintext try to an agent in strict mode in this time. */
export const PLAINTEXT_RETRY_MS = 30_000;

/** At most this long a plaintext try waits for the first agent list of the account. */
export const HINT_WAIT_MS = 5_000;

interface StrictModeState {
  /** Agents that answered a plaintext try as an agent in strict mode. */
  refused: ReadonlySet<string>;
  /** Agents whose entry in the agent list says `strict_mode: true`. */
  hinted: ReadonlySet<string>;
}

export const useStrictModeStore = create<StrictModeState>()(() => ({
  refused: new Set(),
  hinted: new Set(),
}));

// Agent ID to the time from which the next plaintext try may go out.
const nextTry = new Map<string, number>();

function setRefused(agentId: string, refused: boolean): void {
  const current = useStrictModeStore.getState().refused;
  if (current.has(agentId) === refused) return;
  const next = new Set(current);
  if (refused) next.add(agentId);
  else next.delete(agentId);
  useStrictModeStore.setState({ refused: next });
}

function pinnedOnThisDevice(agentId: string): boolean {
  const state = useSecureChannelStore.getState();
  return state.pinned.has(agentId) || state.pinnedElsewhere.has(agentId);
}

/** A `4026` close, or a `403` `secure_channel_required`, on a plaintext route. */
export function noteStrictRefusal(agentId: string, now: number = Date.now()): void {
  if (pinnedOnThisDevice(agentId)) return;
  const at = nextTry.get(agentId);
  // A try that this device claimed already set the next turn.
  if (at === undefined || at < now) nextTry.set(agentId, now + PLAINTEXT_RETRY_MS);
  setRefused(agentId, true);
}

/** The agent answered on a plaintext route: it is not in strict mode now. */
export function notePlaintextAnswer(agentId: string): void {
  if (!nextTry.has(agentId)) return;
  nextTry.delete(agentId);
  setRefused(agentId, false);
}

/**
 * Milliseconds until a plaintext try to this agent may go out; `0` claims
 * this turn, and the next one comes 30 seconds later.
 */
export function claimPlaintextTry(agentId: string, now: number = Date.now()): number {
  const at = nextTry.get(agentId);
  if (at === undefined) return 0;
  if (at > now) return at - now;
  nextTry.set(agentId, now + PLAINTEXT_RETRY_MS);
  return 0;
}

/**
 * Wait for this device's turn to try a plaintext connection to the agent.
 * Resolves `true` when it waited: the caller then reads the pins again, since
 * one can have come meanwhile.
 */
export async function waitForPlaintextTurn(
  agentId: string,
  sleep: (ms: number) => Promise<void> = (ms) =>
    new Promise((resolve) => {
      setTimeout(resolve, ms);
    }),
): Promise<boolean> {
  let waited = false;
  for (;;) {
    const wait = claimPlaintextTry(agentId);
    if (wait <= 0) return waited;
    waited = true;
    await sleep(wait);
  }
}

/** Forget what the relay said about one agent, or about every agent (`null`). */
export function forgetStrictRefusals(agentId: string | null): void {
  if (agentId === null) {
    nextTry.clear();
    useStrictModeStore.setState({ refused: new Set() });
    return;
  }
  nextTry.delete(agentId);
  setRefused(agentId, false);
}

const hintListeners = new Set<(agentId: string) => void>();

/**
 * Called with the agent ID when the list hint of an agent that this device
 * has no pin for changed, so that a channel that the hint held back connects
 * again.
 */
export function onStrictHintChange(listener: (agentId: string) => void): () => void {
  hintListeners.add(listener);
  return () => {
    hintListeners.delete(listener);
  };
}

/** The agents whose entry in the agent list says strict mode. */
export function setStrictModeHints(agentIds: Iterable<string>): void {
  const next = new Set(agentIds);
  const current = useStrictModeStore.getState().hinted;
  const changed = [
    ...[...next].filter((agentId) => !current.has(agentId)),
    ...[...current].filter((agentId) => !next.has(agentId)),
  ];
  if (changed.length === 0) return;
  useStrictModeStore.setState({ hinted: next });
  // The relay says that an agent whose hint went left strict mode: its refusals are over too.
  for (const agentId of current) {
    if (!next.has(agentId)) forgetStrictRefusals(agentId);
  }
  for (const agentId of changed) {
    if (pinnedOnThisDevice(agentId)) continue;
    for (const listener of [...hintListeners]) listener(agentId);
  }
}

/** Whether the list hint holds back an agent that this device has no pin for. */
function holdsAnyHint(): boolean {
  return [...useStrictModeStore.getState().hinted].some((agentId) => !pinnedOnThisDevice(agentId));
}

/**
 * While a hint holds, the list is read again at this interval while the tab
 * is visible, so a missed online notice cannot hold an agent back for long.
 */
const HINT_REFRESH_MS = 60_000;

// Resolves once the agent list of the account was read, or the wait ended:
// true when it waited.
let hintWaiter: (() => Promise<boolean>) | null = null;

/**
 * Waits for the agent list of the account, at most `HINT_WAIT_MS`, so a page
 * that just loaded does not try plaintext before it knows the hint. Resolves
 * `true` when it waited: the caller then reads the pins again.
 */
export async function waitForStrictHints(): Promise<boolean> {
  return (await hintWaiter?.()) ?? false;
}

/** Whether the list hint holds back every plaintext try to this agent: it says strict mode, and this device has no pin for it. */
export function strictHintHolds(agentId: string): boolean {
  return useStrictModeStore.getState().hinted.has(agentId) && !pinnedOnThisDevice(agentId);
}

/** {@link waitForStrictHints}, then {@link strictHintHolds}. */
export async function strictHintHoldsBack(agentId: string): Promise<boolean> {
  await waitForStrictHints();
  return strictHintHolds(agentId);
}

/**
 * Keep the list hints in step with the agent list in the query cache, which
 * every screen reads. Until the list of the account has an answer, a
 * plaintext try first asks for it, and waits at most `HINT_WAIT_MS`.
 * Returns the stop; a new account gets a new watcher.
 */
export function watchAgentListForStrictHints(client: QueryClient): () => void {
  const key = queryKeys.agents();
  const hash = hashKey(key);
  const apply = (): void => {
    const agents = client.getQueryData<Agent[]>(key);
    if (agents === undefined) return;
    setStrictModeHints(agents.filter((agent) => agent.strictMode).map((agent) => agent.agentId));
  };
  apply();
  let answered = client.getQueryData(key) !== undefined;
  let first: Promise<void> | null = null;
  const stopListening = client.getQueryCache().subscribe((event) => {
    if (event.type !== 'updated' || event.query.queryHash !== hash) return;
    if (event.action.type === 'success') {
      answered = true;
      apply();
    } else if (event.action.type === 'error') {
      answered = true;
    }
  });
  // Keeps the list active while a hint holds (and only then), so that the
  // online notice that the relay sends after each mode change reads it again
  // on any page, and a held-back channel connects when the hint goes.
  const keeperOptions: QueryObserverOptions<Agent[]> = {
    queryKey: key,
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: () => holdsAnyHint(),
    refetchInterval: () => (holdsAnyHint() ? HINT_REFRESH_MS : false),
    // A background read: a failure must not show the error toast each minute.
    meta: { silent: true },
  };
  const keeper = new QueryObserver<Agent[]>(client, keeperOptions);
  const stopKeeping = keeper.subscribe(() => undefined);
  // The observer reads `enabled` and the interval only when the query
  // changes; a hint or a pin can change after that, so set them again.
  const resync = (): void => {
    keeper.setOptions(keeperOptions);
  };
  const stopHintSync = useStrictModeStore.subscribe((state, previous) => {
    if (state.hinted !== previous.hinted) resync();
  });
  const stopPinSync = useSecureChannelStore.subscribe((state, previous) => {
    if (state.pinned !== previous.pinned || state.pinnedElsewhere !== previous.pinnedElsewhere) {
      resync();
    }
  });
  const loader = async (): Promise<boolean> => {
    if (answered) return false;
    first ??= client
      .fetchQuery({ queryKey: key, queryFn: listAgents, meta: { silent: true } })
      .then(
        () => undefined,
        () => undefined,
      )
      .finally(() => {
        answered = true;
      });
    let timer: ReturnType<typeof setTimeout> | undefined;
    await Promise.race([
      first,
      new Promise<void>((resolve) => {
        timer = setTimeout(resolve, HINT_WAIT_MS);
      }),
    ]);
    clearTimeout(timer);
    return true;
  };
  hintWaiter = loader;
  return () => {
    stopListening();
    stopHintSync();
    stopPinSync();
    stopKeeping();
    if (hintWaiter === loader) hintWaiter = null;
    setStrictModeHints([]);
  };
}

let stopWatching: (() => void) | null = null;

/**
 * A new pin, or another account: the old answers do not apply. Called once
 * from `install.ts`.
 */
export function watchStrictRefusals(): void {
  stopWatching?.();
  stopWatching = onAgentSecurityChange(forgetStrictRefusals);
}
