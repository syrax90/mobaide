import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentCustomAgentTypes, CustomAgentType } from '../../api/customAgentTypeRepository';
import type { AgentVersionInfo } from '../../protocol/dto/agentVersion';

/**
 * The custom agent types of a computer (PROTOCOL.md "Custom agent types on the
 * agent"): its own list when `/api/version` says `custom_agent_types.local`,
 * and no list otherwise.
 */
const api = vi.hoisted(() => ({
  capabilities: null as AgentVersionInfo | null,
  agentReads: [] as string[],
}));

vi.mock('../../api/agentCapabilities', () => ({
  fetchAgentCapabilities: (): Promise<AgentVersionInfo> =>
    api.capabilities === null
      ? Promise.reject(new Error('probe failed'))
      : Promise.resolve(api.capabilities),
}));

vi.mock('../../api/customAgentTypeRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/customAgentTypeRepository')>()),
  listAgentCustomAgentTypes: (agentId: string): Promise<AgentCustomAgentTypes> => {
    api.agentReads.push(agentId);
    return Promise.resolve({ types: [ON_COMPUTER] });
  },
}));

const { useCustomAgentTypes } = await import('./useCustomAgentTypes');

const type = (id: string, name: string): CustomAgentType => ({
  id,
  name,
  command: name.toLowerCase(),
  createdAt: '2026-12-01T10:00:00Z',
  updatedAt: '2026-12-01T10:00:00Z',
});
const ON_COMPUTER = type('aaaaaaaaaaaa', 'Local');

const version = (customAgentTypes: unknown): AgentVersionInfo =>
  ({ capabilities: { custom_agent_types: customAgentTypes } }) as unknown as AgentVersionInfo;

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.capabilities = null;
  api.agentReads = [];
});

describe('useCustomAgentTypes', () => {
  it("reads a computer's own list when the probe says so", async () => {
    const hook = renderHook(
      () => useCustomAgentTypes('agent-1', { probe: { data: version({ local: true }) } }),
      { wrapper },
    );

    await waitFor(() => {
      expect(hook.result.current.types).toEqual([ON_COMPUTER]);
    });
    expect(hook.result.current.scope).toBe('agent');
    expect(api.agentReads).toEqual(['agent-1']);
  });

  it.each([
    ['an older agent', version(undefined)],
    ['a capability that is not an explicit true', version({ local: 'true' })],
  ])('has no list for %s, and says that it needs an update', async (_case, data) => {
    const hook = renderHook(() => useCustomAgentTypes('agent-1', { probe: { data } }), { wrapper });
    await waitFor(() => {
      expect(client.isFetching()).toBe(0);
    });

    expect(hook.result.current).toEqual({ scope: 'updateNeeded', types: undefined });
    expect(api.agentReads).toEqual([]);
  });

  it('reads no list while the probe has no answer', () => {
    const hook = renderHook(
      () => useCustomAgentTypes('agent-1', { probe: { data: undefined } }),
      { wrapper },
    );

    expect(hook.result.current).toEqual({ scope: 'unknown', types: undefined });
    expect(api.agentReads).toEqual([]);
  });

  it('probes by itself without a probe of the caller', async () => {
    api.capabilities = version({ local: true });
    const own = renderHook(() => useCustomAgentTypes('agent-1'), { wrapper });
    await waitFor(() => {
      expect(own.result.current.scope).toBe('agent');
    });

    api.capabilities = version(undefined);
    const older = renderHook(() => useCustomAgentTypes('agent-2'), { wrapper });
    await waitFor(() => {
      expect(older.result.current.scope).toBe('updateNeeded');
    });

    // A probe that failed says nothing about the version of the computer.
    api.capabilities = null;
    const failed = renderHook(() => useCustomAgentTypes('agent-3'), { wrapper });
    await waitFor(() => {
      expect(client.isFetching()).toBe(0);
    });
    expect(failed.result.current).toEqual({ scope: 'unknown', types: undefined });
  });
});
