import { beforeEach, describe, expect, it } from 'vitest';
import { stubLocalStorage } from '../test/localStorageStub';

// Before importing the store, so zustand's
// `createJSONStorage(() => window.localStorage)` captures the stand-in.
stubLocalStorage();

const { useSessionsPanelStore } = await import('./sessionsPanelStore');

const STORAGE_KEY = 'mobaide-sessions-panel';

function seed(state: Record<string, unknown>) {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ state, version: 0 }));
}

beforeEach(() => {
  useSessionsPanelStore.setState({ pinned: false, collapsed: [] });
  window.localStorage.clear();
});

describe('hydration', () => {
  it('restores a persisted pin', async () => {
    seed({ pinned: true });

    await useSessionsPanelStore.persist.rehydrate();

    expect(useSessionsPanelStore.getState().pinned).toBe(true);
  });

  it('treats anything but a real boolean as unpinned', async () => {
    // The same untrusted-boundary rule as `terminalPrefsStore`: a truthy
    // string hand-edited into storage must not dock a 300 px rail beside the
    // grid on every terminal visit.
    seed({ pinned: 'yes' });

    await useSessionsPanelStore.persist.rehydrate();

    expect(useSessionsPanelStore.getState().pinned).toBe(false);
  });

  const many = Array.from({ length: 205 }, (_, i) => `a${String(i)}`);

  it.each([
    ['foreign entries', ['a1', 7, null, { key: 'a2' }, 'a1/w:app'], ['a1', 'a1/w:app']],
    ['a string', 'a1', []],
    ['more folds than the cap', many, many.slice(-200)],
  ])('keeps only the newest string keys of a persisted fold list with %s', async (_case, saved, kept) => {
    // A string here would be spread into single letters by the next toggle.
    seed({ collapsed: saved });

    await useSessionsPanelStore.persist.rehydrate();

    expect(useSessionsPanelStore.getState().collapsed).toEqual(kept);
  });
});

describe('collapsed', () => {
  it('folds and unfolds a node, and forgets the oldest fold past the cap', () => {
    const { toggleCollapsed } = useSessionsPanelStore.getState();

    toggleCollapsed('a1/w:app');
    toggleCollapsed('a1');
    toggleCollapsed('a1/w:app');
    expect(useSessionsPanelStore.getState().collapsed).toEqual(['a1']);

    for (let i = 0; i < 200; i++) toggleCollapsed(`a2/w:${String(i)}`);
    const collapsed = useSessionsPanelStore.getState().collapsed;
    expect(collapsed).toHaveLength(200);
    expect(collapsed).not.toContain('a1');
    expect(collapsed[0]).toBe('a2/w:0');
  });
});
