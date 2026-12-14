import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { QueuedOrder } from './orderQueue';

/**
 * The waiting orders of the account screen follow the queue: an entry that
 * grows too old leaves at its own time, also when nothing writes the queue.
 */
vi.mock('./requestTransport', () => ({
  onRequestChannelOpen: () => () => undefined,
  sendAgentRequest: () => Promise.resolve({ status: 503 }),
}));

vi.mock('./runtime', () => ({
  signedInUserId: () => USER,
  useSecureChannelStore: { subscribe: () => () => undefined },
}));

const { MAX_ORDER_AGE_MS, ORDER_PATHS, orderQueueStore } = await import('./orderQueue');
const { installOrderQueue, useQueuedOrders } = await import('./orders');

const USER = 'user-1';

function fakeStorage() {
  const items = new Map<string, string>();
  return {
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => {
      items.set(key, value);
    },
    removeItem: (key: string) => {
      items.delete(key);
    },
  };
}

function order(requestId: string, createdAt: number): QueuedOrder {
  return {
    agent_id: 'agent-1',
    path: ORDER_PATHS.remove,
    body: { device_id: 'x' },
    request_id: requestId,
    created_at: createdAt,
  };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  installOrderQueue(null);
  vi.useRealTimers();
});

describe('useQueuedOrders', () => {
  it('drops each entry when it grows too old, with no write to the queue, also past the longest browser timer', () => {
    const start = Date.now();
    const store = orderQueueStore(fakeStorage());
    store.write(USER, [order('r-old', start - MAX_ORDER_AGE_MS + 10_000), order('r-new', start)]);
    installOrderQueue(store);

    const { result, unmount } = renderHook(() => useQueuedOrders());
    const shown = (): string[] => result.current.map((entry) => entry.request_id);
    const atStart = shown();
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    const beforeTheFirstLimit = shown();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    const afterTheFirstLimit = shown();
    // "r-new" grows too old 30 days after the start: longer than one browser timer.
    act(() => {
      vi.advanceTimersByTime(MAX_ORDER_AGE_MS - 10_001);
    });
    const beforeTheSecondLimit = shown();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    const afterTheSecondLimit = shown();
    unmount();

    expect(atStart).toEqual(['r-old', 'r-new']);
    expect(beforeTheFirstLimit).toEqual(['r-old', 'r-new']);
    expect(afterTheFirstLimit).toEqual(['r-new']);
    expect(beforeTheSecondLimit).toEqual(['r-new']);
    expect(afterTheSecondLimit).toEqual([]);
  });
});
