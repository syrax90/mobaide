/**
 * Takes a pairing code out of the address bar as early as the page can, and
 * keeps it for the pairing page.
 *
 * A `/pair#…` link carries a one-time secret in its fragment. `main.tsx`
 * calls `scrubPairingFragment` before the session loads, so the code is gone
 * from the address bar and from the history entry while the app still shows
 * its splash.
 *
 * The code then waits in two places. In memory, for the pairing page of this
 * page load. And in `sessionStorage`, because the scrub cannot know yet
 * whether the visitor is signed in: a signed-out visitor goes through sign-in,
 * and a sign-in that loads the page again would lose the memory copy. The
 * pairing page removes the stored copy when it uses the code.
 *
 * `sessionStorage`, matching the user JWT: a code is single-use and
 * short-lived, and one left on disk after the tab closed could only ever be
 * replayed. Per-tab is also correct: two tabs that open two links must not
 * overwrite each other's code.
 */
import { decodePairingFragment } from '../../protocol/pairingPayload';
import { PAIR_PATH } from './pairPaths';

export const PAIRING_HANDOFF_KEY = 'mobaide-pairing';

type HandoffStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

let scrubbed: string | null = null;

function storage(): HandoffStorage | null {
  try {
    return sessionStorage;
  } catch {
    return null;
  }
}

export function readPairingHandoff(store: HandoffStorage | null = storage()): string | null {
  try {
    return store?.getItem(PAIRING_HANDOFF_KEY) ?? null;
  } catch {
    return null;
  }
}

export function writePairingHandoff(code: string, store: HandoffStorage | null = storage()): void {
  try {
    store?.setItem(PAIRING_HANDOFF_KEY, code);
  } catch {
    // Storage denied (private mode, partitioned context). The memory copy
    // serves this page load; only a sign-in that loads the page again loses
    // the code.
  }
}

export function clearPairingHandoff(store: HandoffStorage | null = storage()): void {
  try {
    store?.removeItem(PAIRING_HANDOFF_KEY);
  } catch {
    // Nothing to do: a code that cannot be removed is still single-use.
  }
}

export function scrubPairingFragment(
  page: { location: Pick<Location, 'pathname' | 'search' | 'hash'>; history: History } = window,
  store: HandoffStorage | null = storage(),
): void {
  const { pathname, search, hash } = page.location;
  if (pathname.replace(/\/+$/, '') !== PAIR_PATH || hash === '') return;
  const code = decodePairingFragment(hash);
  if (code !== null) {
    scrubbed = code;
    writePairingHandoff(code, store);
  }
  // `replaceState`, so the fragment is not in a history entry that Back opens.
  page.history.replaceState(page.history.state, '', `${pathname}${search}`);
}

/** The code that the scrub took in this page load, one time. */
export function takeScrubbedPairingCode(): string | null {
  const code = scrubbed;
  scrubbed = null;
  return code;
}
