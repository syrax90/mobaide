/**
 * The orders that did not reach their agent (PROTOCOL.md "Secure channel order
 * queue"), one queue for each account. An entry holds the agent ID, the order
 * path, the body, the request ID, the time it was made, and the name of the
 * device that the order is about. Bodies hold public keys, device IDs and
 * names only, so `localStorage` is the place, next to the other per-account
 * facts of the secure channel.
 */
import { isValidAgentId, isValidUserId } from '../protocol/ids';
import type { AccountOrderQueue } from './runtime';

export const ORDER_QUEUE_KEY = 'mobaide-secure-channel-orders';
export const MAX_QUEUED_ORDERS = 200;
export const MAX_ORDER_AGE_MS = 30 * 24 * 60 * 60 * 1000;
const REQUEST_ID_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;

/** The orders that can wait in the queue, with their methods. */
export const ORDER_PATHS = {
  add: '/api/secure/devices',
  remove: '/api/secure/devices/remove',
} as const;

export type OrderPath = (typeof ORDER_PATHS)[keyof typeof ORDER_PATHS];

const ORDER_PATH_SET: ReadonlySet<string> = new Set(Object.values(ORDER_PATHS));

export interface QueuedOrder {
  agent_id: string;
  path: OrderPath;
  body: Record<string, unknown>;
  request_id: string;
  /** Unix milliseconds. */
  created_at: number;
  /**
   * The name of the device that the order adds or removes, for the list of
   * waiting orders. Kept on this device only; the order never carries it.
   */
  device_name?: string;
}

export interface OrderQueueStore extends AccountOrderQueue {
  /** The entries of one account, oldest first, without the ones too old. */
  read(userId: string): QueuedOrder[];
  /** Writes the entries that are still fresh. */
  write(userId: string, orders: QueuedOrder[]): void;
  /**
   * Adds one entry at the end. `false` when the queue is full: then nothing
   * is kept, and the caller tells the user that the order was not saved.
   */
  append(userId: string, order: QueuedOrder): boolean;
}

function asOrder(value: unknown): QueuedOrder | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null;
  const entry = value as Record<string, unknown>;
  const {
    agent_id: agentId,
    path,
    body,
    request_id: requestId,
    created_at: createdAt,
    device_name: deviceName,
  } = entry;
  if (
    !isValidAgentId(agentId) ||
    typeof path !== 'string' ||
    !ORDER_PATH_SET.has(path) ||
    typeof body !== 'object' ||
    body === null ||
    Array.isArray(body) ||
    typeof requestId !== 'string' ||
    !REQUEST_ID_PATTERN.test(requestId) ||
    typeof createdAt !== 'number' ||
    !Number.isFinite(createdAt)
  ) {
    return null;
  }
  return {
    agent_id: agentId,
    path: path as OrderPath,
    body: body as Record<string, unknown>,
    request_id: requestId,
    created_at: createdAt,
    ...(typeof deviceName === 'string' && deviceName.trim() !== ''
      ? { device_name: deviceName }
      : {}),
  };
}

type Entries = [string, QueuedOrder[]][];

function parseEntries(text: string | null): Entries {
  try {
    const stored: unknown = JSON.parse(text ?? '[]');
    if (!Array.isArray(stored)) return [];
    const entries: Entries = [];
    for (const entry of stored as unknown[]) {
      if (!Array.isArray(entry)) continue;
      const [userId, orders] = entry as unknown[];
      if (!isValidUserId(userId) || !Array.isArray(orders)) continue;
      entries.push([
        userId,
        (orders as unknown[]).map(asOrder).filter((order) => order !== null),
      ]);
    }
    return entries;
  } catch {
    return [];
  }
}

export function orderQueueStore(
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null,
  now: () => number = Date.now,
): OrderQueueStore {
  // Where the browser refuses the storage, the queue lives for this page only.
  let memory: Entries = [];
  let inMemory = storage === null;

  const readAll = (): Entries => {
    if (inMemory || storage === null) return memory;
    try {
      return parseEntries(storage.getItem(ORDER_QUEUE_KEY));
    } catch {
      inMemory = true;
      return memory;
    }
  };

  const writeAll = (entries: Entries): void => {
    memory = entries;
    if (inMemory || storage === null) return;
    try {
      if (entries.length === 0) storage.removeItem(ORDER_QUEUE_KEY);
      else storage.setItem(ORDER_QUEUE_KEY, JSON.stringify(entries));
    } catch {
      inMemory = true;
    }
  };

  const fresh = (orders: readonly QueuedOrder[]): QueuedOrder[] => {
    const oldest = now() - MAX_ORDER_AGE_MS;
    return orders.filter((order) => order.created_at >= oldest);
  };

  const store: OrderQueueStore = {
    read(userId) {
      return fresh(readAll().find(([owner]) => owner === userId)?.[1] ?? []);
    },
    write(userId, orders) {
      const others = readAll().filter(([owner]) => owner !== userId);
      const kept = fresh(orders);
      writeAll(kept.length === 0 ? others : [...others, [userId, kept]]);
    },
    append(userId, order) {
      const current = store.read(userId);
      if (current.length >= MAX_QUEUED_ORDERS) return false;
      store.write(userId, [...current, order]);
      return true;
    },
    clear(userId) {
      store.write(userId, []);
    },
  };
  return store;
}
