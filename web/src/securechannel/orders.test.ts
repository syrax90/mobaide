// @vitest-environment node
import { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../api/agentRepository';
import { queryKeys } from '../lib/queryKeys';
import { fakeScheduler } from '../realtime/__testing__/fakeSocket';
import type { QueuedOrder } from './orderQueue';
import {
  AgentRequestChannel,
  type AgentRequest,
  type AgentResponse,
  type RequestSocket,
} from './requestChannel';

/**
 * The order queue of PROTOCOL.md "Secure channel order queue", on a real
 * store over a fake `localStorage`. The request channel is a fake that
 * answers each request ID with a set status.
 */
const agent = vi.hoisted(() => ({
  sent: [] as string[],
  answers: new Map<string, number>(),
  /** When set, the request channel that carries each request instead of `answers`. */
  channel: null as { request: (request: AgentRequest) => Promise<AgentResponse> } | null,
  /** The agents that this device holds an approval ticket for. */
  tickets: new Set<string>(),
  /** Each `requests` connection that was opened only for a ticket. */
  ticketOpens: [] as string[],
}));

vi.mock('./requestTransport', () => ({
  onRequestChannelOpen: () => () => undefined,
  openRequestChannelForTicket: (agentId: string) => {
    if (agent.tickets.has(agentId)) agent.ticketOpens.push(agentId);
    return Promise.resolve();
  },
  sendAgentRequest: (_agentId: string, request: AgentRequest) => {
    const requestId = request.requestId ?? '';
    agent.sent.push(requestId);
    if (agent.channel !== null) return agent.channel.request(request);
    return Promise.resolve({ status: agent.answers.get(requestId) ?? 503 });
  },
}));

vi.mock('./runtime', () => ({
  signedInUserId: () => USER,
  anyApprovalTicketHeld: () => agent.tickets.size > 0,
  holdsApprovalTicket: (agentId: string) => agent.tickets.has(agentId),
  onApprovalTicketsChange: () => () => undefined,
}));

const { MAX_QUEUED_ORDERS, ORDER_PATHS, orderQueueStore } = await import('./orderQueue');
const { flushOrders, installOrderQueue, sendOrder } = await import('./orders');
const { RETRY_AFTER_MS, watchAgentListForOrders } = await import('./orderQueueWatcher');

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

function order(requestId: string, agentId = 'agent-1'): QueuedOrder {
  return {
    agent_id: agentId,
    path: ORDER_PATHS.add,
    body: { device_key: 'ab'.repeat(32) },
    request_id: requestId,
    created_at: Date.now(),
  };
}

/**
 * A real request channel on a socket that the test plays: the relay takes the
 * token, the agent's open result is ok, and the agent answers each request ID
 * with its status in `answers`. Only such an answer came from the agent.
 */
function answerInTheChannel(): void {
  agent.channel = new AgentRequestChannel({
    openSocket: () => {
      const socket: RequestSocket = {
        onopen: null,
        onmessage: null,
        onclose: null,
        send(data) {
          const { request_id: requestId } = JSON.parse(data) as { request_id: string };
          const status = agent.answers.get(requestId) ?? 503;
          socket.onmessage?.({ data: JSON.stringify({ request_id: requestId, status }) });
        },
        close: () => undefined,
        failRecord: () => undefined,
      };
      setTimeout(() => {
        socket.onopen?.();
      }, 0);
      return Promise.resolve({ kind: 'socket', socket });
    },
    scheduler: fakeScheduler().scheduler,
  });
}

let store: ReturnType<typeof orderQueueStore>;

beforeEach(() => {
  agent.sent.length = 0;
  agent.answers.clear();
  agent.channel = null;
  agent.tickets.clear();
  agent.ticketOpens.length = 0;
  store = orderQueueStore(fakeStorage());
  installOrderQueue(store);
});

afterEach(() => {
  installOrderQueue(null);
});

const queued = (): string[] => store.read(USER).map((entry) => entry.request_id);

describe('order queue', () => {
  it('drops an entry after 2xx, 400, 403, 404 or 409 and keeps it after any other answer', async () => {
    const ends = [200, 201, 400, 403, 404, 409];
    const keeps = [401, 405, 408, 422, 429, 500, 503, 504];
    answerInTheChannel();
    for (const status of [...ends, ...keeps]) {
      store.write(USER, [order('r-1')]);
      agent.answers.set('r-1', status);

      await flushOrders('agent-1');

      expect(queued(), String(status)).toEqual(ends.includes(status) ? [] : ['r-1']);
    }
  });

  it('sends the entries of one agent in order and stops at the first one that stays', async () => {
    answerInTheChannel();
    store.write(USER, [order('r-1'), order('r-2'), order('r-3'), order('r-4', 'agent-2')]);
    agent.answers.set('r-1', 409);
    agent.answers.set('r-2', 503);

    await flushOrders('agent-1');
    const afterFirstRun = queued();
    agent.answers.set('r-2', 201);
    agent.answers.set('r-3', 201);
    await flushOrders('agent-1');

    expect(afterFirstRun).toEqual(['r-2', 'r-3', 'r-4']);
    expect(agent.sent).toEqual(['r-1', 'r-2', 'r-2', 'r-3']);
    expect(queued()).toEqual(['r-4']);
  });

  it('ends an entry only with an answer that the agent sent inside the channel', async () => {
    store.write(USER, [order('r-1')]);
    agent.answers.set('r-1', 403);
    // The same status, made by this client itself (as for a close code): no answer.
    agent.channel = { request: () => Promise.resolve({ status: 403 }) };
    await flushOrders('agent-1');
    const afterOwnAnswer = queued();
    answerInTheChannel();
    await flushOrders('agent-1');

    expect(afterOwnAnswer).toEqual(['r-1']);
    expect(agent.sent).toEqual(['r-1', 'r-1']);
    expect(queued()).toEqual([]);
  });

  it('keeps no new entry when the queue is full and drops none of the old ones', async () => {
    const full = Array.from({ length: MAX_QUEUED_ORDERS }, (_, index) => order(`old-${index}`));
    store.write(USER, full);

    const offline = await sendOrder('agent-1', ORDER_PATHS.add, { device_key: 'cd'.repeat(32) }, false);
    const unanswered = await sendOrder('agent-1', ORDER_PATHS.remove, { device_id: 'x' }, true);

    expect(offline).toEqual({ kind: 'notSaved' });
    expect(unanswered).toEqual({ kind: 'notSaved', response: { status: 503 } });
    expect(queued()).toEqual(full.map((entry) => entry.request_id));
  });

  it('sends and keeps no order for an agent whose list entry takes none, and keeps one for an unlisted agent', async () => {
    const body = { device_id: 'x' };

    const outdated = await sendOrder('agent-1', ORDER_PATHS.remove, body, true, false);
    const unlisted = await sendOrder('agent-2', ORDER_PATHS.remove, body, false);

    expect(outdated).toEqual({ kind: 'updateComputer' });
    expect(unlisted).toEqual({ kind: 'queued' });
    expect(agent.sent).toEqual([]);
    expect(store.read(USER).map((entry) => entry.agent_id)).toEqual(['agent-2']);
  });
});

describe('order queue watcher', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  const agentList = (online: boolean): Agent[] => [
    {
      agentId: 'agent-1',
      name: 'Desk',
      online,
      createdAt: '2026-01-01T00:00:00Z',
      lastSeenAt: null,
      agentVersion: null,
      agentProtocolVersion: null,
      supportsUninstall: false,
      supportsDeviceOrders: false,
      strictMode: false,
    },
  ];

  it('sends the entries of an online agent again 30 s after a run that left them, until it goes offline', async () => {
    // No agent answer: the entry stays after each run.
    store.write(USER, [order('r-1')]);
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    client.setQueryData(queryKeys.agents(), agentList(true));

    const stop = watchAgentListForOrders(client);
    await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS - 1);
    const beforeRetry = [...agent.sent];
    await vi.advanceTimersByTimeAsync(1);
    const afterRetry = [...agent.sent];
    client.setQueryData(queryKeys.agents(), agentList(false));
    await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS * 3);
    stop();

    expect(beforeRetry).toEqual(['r-1']);
    expect(afterRetry).toEqual(['r-1', 'r-1']);
    expect(agent.sent).toEqual(['r-1', 'r-1']);
    expect(queued()).toEqual(['r-1']);
  });

  it('opens the requests connection for a held approval ticket when the agent comes online, and again each 30 s until the ticket is gone', async () => {
    agent.tickets.add('agent-1');
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    client.setQueryData(queryKeys.agents(), agentList(false));

    const stop = watchAgentListForOrders(client);
    await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS * 2);
    const whileOffline = [...agent.ticketOpens];
    client.setQueryData(queryKeys.agents(), agentList(true));
    await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS - 1);
    const whenOnline = [...agent.ticketOpens];
    await vi.advanceTimersByTimeAsync(1);
    const afterRetry = [...agent.ticketOpens];
    // The agent took the ticket.
    agent.tickets.clear();
    await vi.advanceTimersByTimeAsync(RETRY_AFTER_MS * 3);
    stop();

    expect(whileOffline).toEqual([]);
    expect(whenOnline).toEqual(['agent-1']);
    expect(afterRetry).toEqual(['agent-1', 'agent-1']);
    expect(agent.ticketOpens).toEqual(['agent-1', 'agent-1']);
    // A ticket is no order: nothing goes out on the order paths.
    expect(agent.sent).toEqual([]);
  });
});
