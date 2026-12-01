// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { removedAgentsStore } from './removedAgents';

function fakeStorage(initial?: string) {
  const items = new Map<string, string>();
  if (initial !== undefined) items.set('mobaide-secure-channel-removed', initial);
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

describe('removedAgentsStore', () => {
  it('keeps the removed computers of each account apart and forgets an empty list', () => {
    const storage = fakeStorage();
    const store = removedAgentsStore(storage);

    store.write('user-1', ['agent-1', 'agent-2']);
    // An ID that would be a property of every object is only a value here.
    store.write('__proto__', ['agent-3']);

    expect(store.read('user-1')).toEqual(['agent-1', 'agent-2']);
    expect(store.read('__proto__')).toEqual(['agent-3']);
    expect(removedAgentsStore(storage).read('user-2')).toEqual([]);

    store.write('user-1', []);
    store.write('__proto__', []);
    expect(storage.items.size).toBe(0);
  });

  it('reads nothing from a value that it did not write', () => {
    for (const stored of [
      'not json',
      '{"user-1":["agent-1"]}',
      '[["user-1","agent-1"]]',
      '[["user/1",["agent-1"]]]',
      '[42,null]',
    ]) {
      expect(removedAgentsStore(fakeStorage(stored)).read('user-1'), stored).toEqual([]);
    }
    expect(
      removedAgentsStore(fakeStorage('[["user-1",["agent-1","a/b",7]]]')).read('user-1'),
    ).toEqual(['agent-1']);
  });

  it('does not throw when the browser refuses the write', () => {
    const store = removedAgentsStore({
      getItem: () => null,
      setItem: () => {
        throw new DOMException('denied', 'SecurityError');
      },
      removeItem: () => undefined,
    });

    expect(() => store.write('user-1', ['agent-1'])).not.toThrow();
  });
});
