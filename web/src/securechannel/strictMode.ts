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
 */
import { create } from 'zustand';
import { onAgentSecurityChange, useSecureChannelStore } from './runtime';

/** The `detail` of the relay's `403` on the proxy route. */
export const SECURE_CHANNEL_REQUIRED_DETAIL = 'secure_channel_required';

/** At most one plaintext try to an agent in strict mode in this time. */
export const PLAINTEXT_RETRY_MS = 30_000;

interface StrictModeState {
  /** Agents that answered a plaintext try as an agent in strict mode. */
  refused: ReadonlySet<string>;
}

export const useStrictModeStore = create<StrictModeState>()(() => ({ refused: new Set() }));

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

let stopWatching: (() => void) | null = null;

/**
 * A new pin, or another account: the old answers do not apply. Called once
 * from `install.ts`.
 */
export function watchStrictRefusals(): void {
  stopWatching?.();
  stopWatching = onAgentSecurityChange(forgetStrictRefusals);
}
