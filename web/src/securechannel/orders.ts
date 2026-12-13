/**
 * Orders to agents (PROTOCOL.md "Secure channel device management" and
 * "Secure channel order queue"). An order travels only on the request channel.
 * One that the agent cannot take now waits in the queue of the account, and
 * goes out in order when a `requests` connection to that agent opens.
 */
import { useSyncExternalStore } from 'react';
import {
  MAX_ORDER_AGE_MS,
  ORDER_QUEUE_KEY,
  type OrderPath,
  type OrderQueueStore,
  type QueuedOrder,
} from './orderQueue';
import { isAgentAnswer, randomRequestId, type AgentResponse } from './requestChannel';
import { onRequestChannelOpen, sendAgentRequest } from './requestTransport';
import { signedInUserId, useSecureChannelStore } from './runtime';

let queue: OrderQueueStore | null = null;
let stopListening: (() => void) | null = null;
let stopQueueEvents: (() => void) | null = null;
const queueListeners = new Set<() => void>();

function queueChanged(): void {
  for (const listener of [...queueListeners]) listener();
}

/**
 * Called each time the queue of the signed-in account may have changed: an
 * entry came or went on this page or in another tab, or the account changed.
 */
export function onOrderQueueChange(listener: () => void): () => void {
  queueListeners.add(listener);
  // Another account loads its own keys, and has its own queue.
  const stopAccount = useSecureChannelStore.subscribe((state, previous) => {
    if (state.keys !== previous.keys) listener();
  });
  return () => {
    queueListeners.delete(listener);
    stopAccount();
  };
}

let snapshot: { userId: string | null; ids: string; orders: readonly QueuedOrder[] } | null =
  null;

/**
 * The entries of the signed-in account, oldest first. The same array while
 * the entries stay the same, so a screen can follow it with
 * `onOrderQueueChange`.
 */
export function queuedOrdersSnapshot(): readonly QueuedOrder[] {
  const userId = signedInUserId();
  const orders = queue === null || userId === null ? [] : queue.read(userId);
  const ids = orders.map((order) => order.request_id).join('\n');
  if (snapshot?.userId !== userId || snapshot.ids !== ids) snapshot = { userId, ids, orders };
  return snapshot.orders;
}

// A browser runs a longer timer at once.
const MAX_TIMER_MS = 2_147_483_647;

/**
 * {@link onOrderQueueChange}, and also when the oldest entry grows too old
 * for the queue, so that its row goes when nothing else changes.
 */
function onOrderQueueOrAgeChange(listener: () => void): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const arm = (): void => {
    clearTimeout(timer);
    timer = undefined;
    const orders = queuedOrdersSnapshot();
    if (orders.length === 0) return;
    const oldest = Math.min(...orders.map((order) => order.created_at));
    const wait = Math.max(oldest + MAX_ORDER_AGE_MS - Date.now(), 0) + 1;
    timer = setTimeout(() => {
      listener();
      arm();
    }, Math.min(wait, MAX_TIMER_MS));
  };
  const stop = onOrderQueueChange(() => {
    listener();
    arm();
  });
  arm();
  return () => {
    stop();
    clearTimeout(timer);
  };
}

/** The orders that wait in the queue of the signed-in account, kept in step with it. */
export function useQueuedOrders(): readonly QueuedOrder[] {
  return useSyncExternalStore(onOrderQueueOrAgeChange, queuedOrdersSnapshot);
}

// One run of the queue for each account and agent: two runs would send the
// same request ID at once, and the second would read as "duplicate".
const flushing = new Set<string>();

/** Bind the queue of the accounts. Called once from `install.ts`. */
export function installOrderQueue(store: OrderQueueStore | null): void {
  queue = store;
  flushing.clear();
  stopListening?.();
  stopListening = onRequestChannelOpen((agentId) => {
    void flushOrders(agentId);
  });
  // Another tab of this browser changed the queue.
  stopQueueEvents?.();
  const onStorage = (event: StorageEvent): void => {
    if (event.key === null || event.key === ORDER_QUEUE_KEY) queueChanged();
  };
  if (typeof window !== 'undefined') window.addEventListener('storage', onStorage);
  stopQueueEvents = () => {
    if (typeof window !== 'undefined') window.removeEventListener('storage', onStorage);
  };
  queueChanged();
}

/**
 * An answer after which a queued order goes away: one that the agent sent in
 * the secure channel, with `2xx`, `400`, `403`, `404` or `409`. Any other
 * answer keeps it. A close code, an open result, a timeout, and every other
 * response that this client made itself count as no answer, and keep it too.
 */
export function endsOrder(response: AgentResponse): boolean {
  if (!isAgentAnswer(response)) return false;
  const { status } = response;
  return (
    (status >= 200 && status < 300) ||
    status === 400 ||
    status === 403 ||
    status === 404 ||
    status === 409
  );
}

const keptListeners = new Set<(agentId: string) => void>();

/**
 * Called with the agent ID each time an order goes into the queue. The watcher
 * uses it to try again later when the agent stays online.
 */
export function onOrderKept(listener: (agentId: string) => void): () => void {
  keptListeners.add(listener);
  return () => {
    keptListeners.delete(listener);
  };
}

/** `false` when the queue is full or missing: the order was not saved. */
function keep(userId: string, order: QueuedOrder): boolean {
  const saved = queue !== null && queue.append(userId, order);
  if (saved) {
    queueChanged();
    for (const listener of [...keptListeners]) listener(order.agent_id);
  }
  return saved;
}

function flushKey(userId: string, agentId: string): string {
  return `${userId}\n${agentId}`;
}

export type OrderResult =
  | { kind: 'answered'; response: AgentResponse }
  /** The order waits in the queue. `response` is what came back now, if anything. */
  | { kind: 'queued'; response?: AgentResponse }
  /** The order had to wait, but the queue is full: it was not saved. */
  | { kind: 'notSaved'; response?: AgentResponse }
  /** The agent list says that this agent takes no orders: none was sent or queued. */
  | { kind: 'updateComputer' };

/**
 * Send one order now, or keep it for later: at once when the agent list shows
 * the agent offline, and after an answer that keeps a queued entry (see
 * `endsOrder`). An order that is not kept has its answer in the result.
 *
 * `supportsDeviceOrders` is the agent's entry in the agent list; leave it out
 * when the list has no entry for the agent. `false`: that agent cannot read the
 * order, now or later, so none is sent or queued.
 *
 * `deviceName` names the device that the order adds or removes in the list of
 * waiting orders. It stays in the queue entry and is never sent.
 */
export async function sendOrder(
  agentId: string,
  path: OrderPath,
  body: Record<string, unknown>,
  online: boolean,
  supportsDeviceOrders?: boolean,
  deviceName?: string | null,
): Promise<OrderResult> {
  if (supportsDeviceOrders === false) return { kind: 'updateComputer' };
  const userId = signedInUserId();
  const order: QueuedOrder = {
    agent_id: agentId,
    path,
    body,
    request_id: randomRequestId(),
    created_at: Date.now(),
    ...(deviceName === undefined || deviceName === null || deviceName.trim() === ''
      ? {}
      : { device_name: deviceName }),
  };
  if (!online) {
    if (userId === null) return { kind: 'answered', response: { status: 503 } };
    return keep(userId, order) ? { kind: 'queued' } : { kind: 'notSaved' };
  }
  const response = await sendAgentRequest(agentId, {
    method: 'POST',
    path,
    body,
    requestId: order.request_id,
  });
  if (endsOrder(response) || userId === null || signedInUserId() !== userId) {
    return { kind: 'answered', response };
  }
  // The same request ID later: a `409` then says that the first one ran.
  return keep(userId, order) ? { kind: 'queued', response } : { kind: 'notSaved', response };
}

/** Whether any order of the signed-in account waits. */
export function anyOrdersWait(): boolean {
  const userId = signedInUserId();
  return queue !== null && userId !== null && queue.read(userId).length > 0;
}

/** Whether orders wait for this agent. */
export function ordersWaitFor(agentId: string): boolean {
  const userId = signedInUserId();
  if (queue === null || userId === null) return false;
  return queue.read(userId).some((order) => order.agent_id === agentId);
}

/**
 * Send the orders that wait for one agent, in order, each with its stored
 * request ID. The first one that the agent does not take stops the run, so a
 * later order never overtakes an earlier one.
 */
export async function flushOrders(agentId: string): Promise<void> {
  const userId = signedInUserId();
  if (queue === null || userId === null) return;
  const key = flushKey(userId, agentId);
  if (flushing.has(key)) return;
  flushing.add(key);
  try {
    for (;;) {
      const store: OrderQueueStore | null = queue;
      if (store === null || signedInUserId() !== userId) return;
      const order = store.read(userId).find((entry) => entry.agent_id === agentId);
      if (order === undefined) return;
      const response = await sendAgentRequest(agentId, {
        method: 'POST',
        path: order.path,
        body: order.body,
        requestId: order.request_id,
      });
      if (signedInUserId() !== userId || queue !== store) return;
      if (!endsOrder(response)) return;
      store.write(
        userId,
        store.read(userId).filter((entry) => entry.request_id !== order.request_id),
      );
      queueChanged();
    }
  } finally {
    flushing.delete(key);
  }
}
