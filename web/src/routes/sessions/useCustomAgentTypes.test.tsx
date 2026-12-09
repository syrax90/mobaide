import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentCustomAgentTypes, CustomAgentType } from '../../api/customAgentTypeRepository';
import type { AgentVersionInfo } from '../../protocol/dto/agentVersion';

/**
 * Which list of custom agent types applies to a computer (PROTOCOL.md "Custom
 * agent types on the agent"): its own list when `/api/version` says
 * `custom_agent_types.local`, the account list otherwise.
 */
const api = vi.hoisted(() => ({
  capabilities: null as AgentVersionInfo | null,
  agentReads: [] as string[],
  accountReads: 0,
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
    return Promise.resolve({ types: [ON_COMPUTER], importDone: false });
  },
  listCustomAgentTypes: (): Promise<CustomAgentType[]> => {
    api.accountReads += 1;
    return Promise.resolve([ON_ACCOUNT]);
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
const ON_ACCOUNT = type('bbbbbbbbbbbb', 'Account');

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
  api.accountReads = 0;
});

describe('useCustomAgentTypes', () => {
  it("reads a computer's own list when the probe says so, and never the account list", async () => {
    const hook = renderHook(
      () => useCustomAgentTypes('agent-1', { probe: { data: version({ local: true }), pending: false } }),
      { wrapper },
    );

    await waitFor(() => {
      expect(hook.result.current.types).toEqual([ON_COMPUTER]);
    });
    expect(hook.result.current).toMatchObject({ scope: 'agent', importDone: false });
    expect(api.agentReads).toEqual(['agent-1']);
    expect(api.accountReads).toBe(0);
  });

  it.each([
    ['an older agent', { data: version(undefined), pending: false }],
    ['a capability that is not an explicit true', { data: version({ local: 'true' }), pending: false }],
    ['a probe that failed', { data: undefined, pending: false }],
  ])('keeps the account list for %s', async (_case, probe) => {
    const hook = renderHook(() => useCustomAgentTypes('agent-1', { probe }), { wrapper });

    await waitFor(() => {
      expect(hook.result.current.types).toEqual([ON_ACCOUNT]);
    });
    expect(hook.result.current.scope).toBe('account');
    expect(api.agentReads).toEqual([]);
  });

  it('reads no list while the probe is on its way', () => {
    const hook = renderHook(
      () => useCustomAgentTypes('agent-1', { probe: { data: undefined, pending: true } }),
      { wrapper },
    );

    expect(hook.result.current).toEqual({ scope: 'unknown', types: undefined, importDone: undefined });
    expect(api.agentReads).toEqual([]);
    expect(api.accountReads).toBe(0);
  });

  it('probes by itself without a probe of the caller', async () => {
    api.capabilities = version({ local: true });
    const own = renderHook(() => useCustomAgentTypes('agent-1'), { wrapper });
    await waitFor(() => {
      expect(own.result.current.scope).toBe('agent');
    });

    api.capabilities = null;
    const failed = renderHook(() => useCustomAgentTypes('agent-2'), { wrapper });
    await waitFor(() => {
      expect(failed.result.current.scope).toBe('account');
    });
  });
});
