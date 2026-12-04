import { describe, expect, it } from 'vitest';
import {
  PAIRING_HANDOFF_KEY,
  clearPairingHandoff,
  readPairingHandoff,
  scrubPairingFragment,
  takeScrubbedPairingCode,
} from './pairingHandoff';

/**
 * A `/pair#…` link carries a one-time pairing secret in its fragment. It must
 * leave the address bar and the history entry before anything else can read
 * the address.
 */
const CODE = `MOBA1|https://relay.test|nonce-1|${'ff'.repeat(32)}|2999999999`;

function page(pathname: string, hash: string, search = '') {
  const replaced: { state: unknown; url: unknown }[] = [];
  const history = {
    state: { key: 'entry-1' },
    replaceState: (state: unknown, _unused: string, url: unknown) => {
      replaced.push({ state, url });
    },
  } as unknown as History;
  return { page: { location: { pathname, search, hash }, history }, replaced };
}

/** The `sessionStorage` of one tab. */
function tabStorage() {
  const items = new Map<string, string>();
  return {
    items,
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => {
      items.set(key, value);
    },
    removeItem: (key: string) => {
      items.delete(key);
    },
  };
}

describe('scrubPairingFragment', () => {
  // The scrub runs before the session loads, so it cannot know whether the
  // visitor must sign in first. A sign-in that loads the page again has only
  // the stored copy.
  it('keeps the code for the trip through sign-in until the pairing page uses it', () => {
    const store = tabStorage();
    const { page: pairPage } = page('/pair', `#${encodeURIComponent(CODE)}`);

    scrubPairingFragment(pairPage, store);
    // The page loads again: the memory of the first load is gone.
    takeScrubbedPairingCode();

    expect(store.items.get(PAIRING_HANDOFF_KEY)).toBe(CODE);
    expect(readPairingHandoff(store)).toBe(CODE);
    clearPairingHandoff(store);
    expect(store.items.size).toBe(0);
  });

  it('still hands the code over in memory when session storage is denied', () => {
    const denied = {
      getItem: () => null,
      setItem: () => {
        throw new DOMException('denied', 'SecurityError');
      },
      removeItem: () => undefined,
    };
    const { page: pairPage, replaced } = page('/pair', `#${encodeURIComponent(CODE)}`);

    scrubPairingFragment(pairPage, denied);

    expect(replaced).toHaveLength(1);
    expect(takeScrubbedPairingCode()).toBe(CODE);
  });

  it('stores nothing for a fragment that is not a pairing code', () => {
    const store = tabStorage();
    const { page: pairPage, replaced } = page('/pair', '#not-a-code!');

    scrubPairingFragment(pairPage, store);

    expect(replaced).toHaveLength(1);
    expect(store.items.size).toBe(0);
    expect(takeScrubbedPairingCode()).toBeNull();
  });

  it('takes the code out of the address and hands it to the pairing page one time', () => {
    const { page: pairPage, replaced } = page('/pair', `#${encodeURIComponent(CODE)}`, '?utm=1');

    scrubPairingFragment(pairPage, tabStorage());

    expect(replaced).toEqual([{ state: { key: 'entry-1' }, url: '/pair?utm=1' }]);
    expect(takeScrubbedPairingCode()).toBe(CODE);
    expect(takeScrubbedPairingCode()).toBeNull();
  });

  it('also scrubs the pairing address with a slash at its end', () => {
    const { page: pairPage, replaced } = page('/pair/', `#${encodeURIComponent(CODE)}`);

    scrubPairingFragment(pairPage, tabStorage());

    expect(replaced.map((entry) => entry.url)).toEqual(['/pair/']);
    expect(takeScrubbedPairingCode()).toBe(CODE);
  });

  it('leaves the address of every other page as it is and takes no code', () => {
    for (const pathname of ['/', '/sessions', '/pairing', '/pair/next']) {
      const { page: otherPage, replaced } = page(pathname, `#${encodeURIComponent(CODE)}`);

      const store = tabStorage();
      scrubPairingFragment(otherPage, store);

      expect(replaced, pathname).toEqual([]);
      expect(store.items.size, pathname).toBe(0);
    }
    expect(takeScrubbedPairingCode()).toBeNull();
  });
});
