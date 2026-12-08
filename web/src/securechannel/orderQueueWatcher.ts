import { QueryObserver, hashKey, type QueryClient } from '@tanstack/react-query';
import { listAgents, type Agent } from '../api/agentRepository';
import { queryKeys } from '../lib/queryKeys';
import { anyOrdersWait, flushOrders, onOrderKept, ordersWaitFor } from './orders';

/** While an agent stays online and orders still wait for it, try again this often. */
export const RETRY_AFTER_MS = 30_000;

/**
 * PROTOCOL.md "Secure channel order queue": when the agent list shows an agent
 * online and orders wait for it, open a `requests` connection for them. This
 * works on every page, also on one that does not show the agent list.
 * `flushOrders` keeps its rule of one run at a time for each agent.
 */
export function watchAgentListForOrders(client: QueryClient): () => void {
  const key = queryKeys.agents();
  const hash = hashKey(key);
  const retries = new Map<string, ReturnType<typeof setTimeout>>();
  // When the last run for each agent ended: a new run waits until 30 s after it.
  const lastEnded = new Map<string, number>();
  let stopped = false;

  // Keeps the agent list active while orders wait (and only then), so that the
  // online and offline notices, which invalidate it, read it again on any page.
  const keeper = new QueryObserver<Agent[]>(client, {
    queryKey: key,
    queryFn: listAgents,
    enabled: () => anyOrdersWait(),
  });
  const stopKeeping = keeper.subscribe(() => undefined);

  const onlineNow = (agentId: string): boolean =>
    client
      .getQueryData<Agent[]>(key)
      ?.some((agent) => agent.agentId === agentId && agent.online) === true;

  const clearRetry = (agentId: string): void => {
    const timer = retries.get(agentId);
    if (timer !== undefined) clearTimeout(timer);
    retries.delete(agentId);
  };

  const scheduleRetry = (agentId: string, delayMs: number): void => {
    if (retries.has(agentId)) return;
    retries.set(
      agentId,
      setTimeout(() => {
        retries.delete(agentId);
        if (!stopped && onlineNow(agentId) && ordersWaitFor(agentId)) flush(agentId);
      }, delayMs),
    );
  };

  const flush = (agentId: string): void => {
    clearRetry(agentId);
    void flushOrders(agentId).then(() => {
      lastEnded.set(agentId, Date.now());
      if (stopped) return;
      // The run left entries (no answer, or an answer that keeps them): try
      // again in 30 s while the agent stays online.
      if (!ordersWaitFor(agentId) || !onlineNow(agentId)) return;
      scheduleRetry(agentId, RETRY_AFTER_MS);
    });
  };

  const run = (): void => {
    const agents = client.getQueryData<Agent[]>(key);
    if (agents === undefined) return;
    const online = new Set(agents.filter((agent) => agent.online).map((agent) => agent.agentId));
    for (const agentId of [...retries.keys()]) {
      if (!online.has(agentId)) clearRetry(agentId);
    }
    for (const agentId of online) {
      if (!ordersWaitFor(agentId)) continue;
      const ended = lastEnded.get(agentId);
      const since = ended === undefined ? RETRY_AFTER_MS : Date.now() - ended;
      if (since >= RETRY_AFTER_MS) flush(agentId);
      else scheduleRetry(agentId, RETRY_AFTER_MS - since);
    }
  };

  run();
  // An order that went into the queue now, for an agent that the list shows
  // online (no answer, a 5xx, a 429): it was just tried, so again in 30 s.
  const stopKept = onOrderKept((agentId) => {
    if (stopped || !onlineNow(agentId)) return;
    lastEnded.set(agentId, Date.now());
    scheduleRetry(agentId, RETRY_AFTER_MS);
  });
  const stopListening = client.getQueryCache().subscribe((event) => {
    if (event.type === 'updated' && event.action.type === 'success' && event.query.queryHash === hash) {
      run();
    }
  });

  return () => {
    stopped = true;
    stopKept();
    stopListening();
    stopKeeping();
    for (const agentId of [...retries.keys()]) clearRetry(agentId);
  };
}
