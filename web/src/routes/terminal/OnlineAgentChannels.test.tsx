import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../../api/agentRepository';
import { stubLocalStorage } from '../../test/localStorageStub';

const seams = vi.hoisted(() => ({
  agents: [] as Agent[],
  /** The agent channels the registry holds open. */
  open: new Set<string>(),
}));

vi.mock('../../realtime/channelRegistry', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../realtime/channelRegistry')>()),
  connectAgentEvents: (_client: unknown, agentId: string) => {
    seams.open.add(agentId);
  },
  disconnectAgentEvents: (agentId: string) => {
    seams.open.delete(agentId);
  },
}));

vi.mock('../../api/agentRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/agentRepository')>()),
  listAgents: () => Promise.resolve(seams.agents),
}));

// Before any persisted store is imported.
stubLocalStorage();

const { useSessionStore } = await import('../../auth/sessionStore');
const { queryKeys } = await import('../../lib/queryKeys');
const { OnlineAgentChannels } = await import('./OnlineAgentChannels');

const agent = (agentId: string, online: boolean): Agent => ({
  agentId,
  name: agentId,
  online,
  createdAt: '2026-12-01T10:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: 8,
  supportsUninstall: false,
  supportsDeviceOrders: false,
  strictMode: false,
});

afterEach(() => {
  cleanup();
  seams.open.clear();
  useSessionStore.setState({ authState: { kind: 'unauthenticated' } });
});

describe('OnlineAgentChannels', () => {
  it('holds a channel for each online agent and lets go of one that goes offline', async () => {
    useSessionStore.setState({ authState: { kind: 'fullyConnected' } });
    seams.agents = [agent('a1', true), agent('a2', false), agent('a3', true)];
    const client = new QueryClient();
    render(
      <QueryClientProvider client={client}>
        <OnlineAgentChannels />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect([...seams.open].sort()).toEqual(['a1', 'a3']);
    });

    // The user channel's `agent.status_changed` refreshes the account's list.
    act(() => {
      client.setQueryData(queryKeys.agents(), [
        agent('a1', true),
        agent('a2', false),
        agent('a3', false),
      ]);
    });

    await waitFor(() => {
      expect([...seams.open]).toEqual(['a1']);
    });
  });
});
