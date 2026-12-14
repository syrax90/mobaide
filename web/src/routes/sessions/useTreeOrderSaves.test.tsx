/**
 * The sessions tree's order saves: one agent's workspaces go out as the
 * agent's whole list with the idle ones kept in their places, quick drops
 * build on each other and a drop that a later one replaced is never sent, a
 * failed save reverts with a toast, and a save queued under one account is
 * never sent once another account has signed in.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../test/localStorageStub';
import type { Agent } from '../../api/agentRepository';
import type { WorkspaceInfo } from '../../api/workspaceRepository';

const api = vi.hoisted(
  (): {
    workspaceSaves: { agentId: string; names: string[] }[];
    agentSaves: string[][];
    fail: boolean;
    /** While set, a save answers only when the test calls its queued release. */
    hold: boolean;
    release: (() => void)[];
  } => ({ workspaceSaves: [], agentSaves: [], fail: false, hold: false, release: [] }),
);

function answer<T>(value: T): Promise<T> {
  if (!api.hold) return api.fail ? Promise.reject(new Error('unreachable')) : Promise.resolve(value);
  // A held save fails or answers by `api.fail` when the test releases it.
  return new Promise<T>((resolve, reject) => {
    api.release.push(() => {
      if (api.fail) reject(new Error('unreachable'));
      else resolve(value);
    });
  });
}

vi.mock('../../api/workspaceRepository', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/workspaceRepository')>();
  const { workspaceInfoSchema } = await import('../../protocol/dto/workspaces');
  return {
    ...actual,
    reorderWorkspaces: (agentId: string, names: readonly string[]) => {
      api.workspaceSaves.push({ agentId, names: [...names] });
      return answer(
        names.map((name, order) => workspaceInfoSchema.parse({ name, path: `/srv/${name}`, order })),
      );
    },
  };
});

vi.mock('../../api/agentRepository', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/agentRepository')>();
  return {
    ...actual,
    reorderAgents: (agentIds: readonly string[]) => {
      api.agentSaves.push([...agentIds]);
      return answer(agentIds.map((id) => agent(id, true)));
    },
  };
});

// Before any persisted store is imported.
stubLocalStorage();

const { workspaceInfoSchema } = await import('../../protocol/dto/workspaces');
const { queryKeys } = await import('../../lib/queryKeys');
const { useSessionStore } = await import('../../auth/sessionStore');
const { applyWorkspacesSnapshot } = await import('../../realtime/workspacesCache');
const { useToastStore } = await import('../../stores/toastStore');
const {
  useOrderedAgents,
  useOrderedWorkspaces,
  useSaveAgentOrder,
  useSaveWorkspaceOrder,
  useWorkspaceOrderOverrides,
} = await import('./useTreeOrderSaves');

function agent(agentId: string, online: boolean): Agent {
  return {
    agentId,
    name: agentId,
    online,
    createdAt: '2026-08-04T10:00:00Z',
    lastSeenAt: null,
    agentVersion: null,
    agentProtocolVersion: null,
    supportsUninstall: false,
    supportsDeviceOrders: false,
    strictMode: false,
  };
}

const rows = (names: readonly string[]): WorkspaceInfo[] =>
  names.map((name, order) => workspaceInfoSchema.parse({ name, path: `/srv/${name}`, order }));

let client: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function signIn(userId: string) {
  useSessionStore.setState({
    session: { accessToken: 't', userId, email: `${userId}@test.local`, role: 'viewer' } as never,
  });
}

const cachedNames = (agentId: string) =>
  client.getQueryData<WorkspaceInfo[]>(queryKeys.workspaces(agentId))?.map((w) => w.name);

const errorToasts = () =>
  useToastStore.getState().toasts.filter((toast) => toast.kind === 'error').map((t) => t.message);

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.workspaceSaves = [];
  api.agentSaves = [];
  api.fail = false;
  api.hold = false;
  api.release = [];
  signIn('u1');
});

afterEach(() => {
  cleanup();
  useToastStore.setState({ toasts: [] });
  useSessionStore.setState({ session: null });
});

describe('useSaveWorkspaceOrder', () => {
  it("sends the agent's whole list with the idle workspaces in their places, and shows it at once", async () => {
    // b, c and d hold sessions; a and e sit under "Other workspaces".
    client.setQueryData(queryKeys.workspaces('a1'), rows(['a', 'b', 'c', 'd', 'e']));
    api.hold = true;
    const { result } = renderHook(
      () => ({
        save: useSaveWorkspaceOrder(),
        shown: useOrderedWorkspaces('a1', client.getQueryData(queryKeys.workspaces('a1'))),
      }),
      { wrapper },
    );

    act(() => {
      result.current.save('a1', ['d', 'b', 'c']);
    });

    await waitFor(() => {
      expect(api.workspaceSaves).toEqual([{ agentId: 'a1', names: ['a', 'd', 'b', 'c', 'e'] }]);
    });
    expect(result.current.shown.map((w) => w.name)).toEqual(['a', 'd', 'b', 'c', 'e']);

    act(() => {
      api.release.shift()?.();
    });

    await waitFor(() => {
      expect(cachedNames('a1')).toEqual(['a', 'd', 'b', 'c', 'e']);
    });
    expect(errorToasts()).toEqual([]);
  });

  it('builds each quick drop on the one before and never sends a drop a later one replaced', async () => {
    client.setQueryData(queryKeys.workspaces('a1'), rows(['a', 'b', 'c', 'd', 'e']));
    api.hold = true;
    const { result } = renderHook(() => useSaveWorkspaceOrder(), { wrapper });

    act(() => {
      result.current('a1', ['c', 'b', 'd']);
    });
    await waitFor(() => {
      expect(api.workspaceSaves).toHaveLength(1);
    });
    act(() => {
      result.current('a1', ['b', 'd', 'c']);
    });
    act(() => {
      result.current('a1', ['d', 'c', 'b']);
    });
    expect(api.workspaceSaves.map((s) => s.names)).toEqual([['a', 'c', 'b', 'd', 'e']]);

    act(() => {
      api.release.shift()?.();
    });
    await waitFor(() => {
      expect(api.workspaceSaves).toHaveLength(2);
    });

    // The middle drop was replaced while it waited, so it never went out.
    expect(api.workspaceSaves.map((s) => s.names)).toEqual([
      ['a', 'c', 'b', 'd', 'e'],
      ['a', 'd', 'c', 'b', 'e'],
    ]);
    act(() => {
      api.release.shift()?.();
    });
    await waitFor(() => {
      expect(cachedNames('a1')).toEqual(['a', 'd', 'c', 'b', 'e']);
    });
  });

  it('reverts a failed save, refetches the list and says so', async () => {
    client.setQueryData(queryKeys.workspaces('a1'), rows(['a', 'b', 'c']));
    const refetch = vi.spyOn(client, 'invalidateQueries');
    api.fail = true;
    const { result } = renderHook(
      () => ({
        save: useSaveWorkspaceOrder(),
        shown: useOrderedWorkspaces('a1', client.getQueryData(queryKeys.workspaces('a1'))),
      }),
      { wrapper },
    );

    act(() => {
      result.current.save('a1', ['c', 'b']);
    });

    await waitFor(() => {
      expect(errorToasts()).toEqual(['Reorder failed — reverted.']);
    });
    expect(result.current.shown.map((w) => w.name)).toEqual(['a', 'b', 'c']);
    expect(refetch).toHaveBeenCalledWith({ queryKey: queryKeys.workspaces('a1') });
  });

  it.each([
    // The save's echo, then `c` created on another device.
    { case: 'a workspace added meanwhile', snapshots: [['b', 'a'], ['b', 'a', 'c']] },
    // The save's echo, then a move back to the list the save started from.
    { case: 'a move back to the old order', snapshots: [['b', 'a'], ['a', 'b']] },
  ])('does not let a late answer overwrite a newer snapshot: $case', async ({ snapshots }) => {
    client.setQueryData(queryKeys.workspaces('a1'), rows(['a', 'b']));
    api.hold = true;
    const { result } = renderHook(() => useSaveWorkspaceOrder(), { wrapper });

    act(() => {
      result.current('a1', ['b', 'a']);
    });
    await waitFor(() => {
      expect(api.release).toHaveLength(1);
    });
    for (const names of snapshots) {
      applyWorkspacesSnapshot(client, 'a1', {
        projects: names.map((name, order) => ({ name, path: `/srv/${name}`, order })),
      });
    }
    const newest = snapshots[snapshots.length - 1];
    expect(cachedNames('a1')).toEqual(newest);

    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(client.isMutating()).toBe(0);
    });
    expect(api.workspaceSaves).toHaveLength(1);
    expect(cachedNames('a1')).toEqual(newest);
  });
});

describe('useSaveWorkspaceOrder replaced saves', () => {
  it('keeps quiet about a failed save that a later drop replaced', async () => {
    client.setQueryData(queryKeys.workspaces('a1'), rows(['a', 'b', 'c']));
    const refetch = vi.spyOn(client, 'invalidateQueries');
    api.hold = true;
    const { result } = renderHook(() => useSaveWorkspaceOrder(), { wrapper });

    act(() => {
      result.current('a1', ['b', 'a', 'c']);
    });
    await waitFor(() => {
      expect(api.release).toHaveLength(1);
    });
    act(() => {
      result.current('a1', ['c', 'b', 'a']);
    });
    api.fail = true;
    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(api.release).toHaveLength(1);
    });
    api.fail = false;
    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(cachedNames('a1')).toEqual(['c', 'b', 'a']);
    });
    expect(api.workspaceSaves.map((save) => save.names)).toEqual([
      ['b', 'a', 'c'],
      ['c', 'b', 'a'],
    ]);
    expect(errorToasts()).toEqual([]);
    expect(refetch).not.toHaveBeenCalled();
  });
});

// The panel mounts these hooks only while Reorder is open, and the Sessions
// screen has its own copy: a save can outlive the copy that queued it.
describe('saves that outlive the hook copy that queued them', () => {
  it('builds a second copy\'s workspace drop on the first copy\'s running save, and keeps its order shown', async () => {
    client.setQueryData(queryKeys.workspaces('a1'), rows(['a', 'b', 'c', 'd']));
    api.hold = true;
    const overrides = renderHook(() => useWorkspaceOrderOverrides(), { wrapper });
    const first = renderHook(() => useSaveWorkspaceOrder(), { wrapper });

    act(() => {
      first.result.current('a1', ['b', 'a']);
    });
    await waitFor(() => {
      expect(api.release).toHaveLength(1);
    });
    // Reorder closes while the save is out, then opens again.
    first.unmount();
    const second = renderHook(() => useSaveWorkspaceOrder(), { wrapper });
    act(() => {
      second.result.current('a1', ['d', 'b']);
    });
    expect(overrides.result.current.a1).toEqual(['d', 'a', 'c', 'b']);

    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(api.workspaceSaves).toHaveLength(2);
    });
    // Built on b, a, c, d (the running save), not on the cached a, b, c, d.
    expect(api.workspaceSaves.map((save) => save.names)).toEqual([
      ['b', 'a', 'c', 'd'],
      ['d', 'a', 'c', 'b'],
    ]);
    // The first save settled without clearing the second one's order.
    expect(overrides.result.current.a1).toEqual(['d', 'a', 'c', 'b']);

    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(overrides.result.current.a1).toBeUndefined();
    });
    expect(cachedNames('a1')).toEqual(['d', 'a', 'c', 'b']);
  });

  it('keeps a second copy\'s agent order shown when the first copy\'s save settles', async () => {
    const listed = [agent('a', true), agent('b', true), agent('c', true)];
    client.setQueryData(queryKeys.agents(), listed);
    api.hold = true;
    const shown = renderHook(() => useOrderedAgents(listed)?.map((a) => a.agentId), { wrapper });
    const first = renderHook(() => useSaveAgentOrder(), { wrapper });

    act(() => {
      first.result.current(['b', 'a', 'c']);
    });
    await waitFor(() => {
      expect(api.release).toHaveLength(1);
    });
    first.unmount();
    const second = renderHook(() => useSaveAgentOrder(), { wrapper });
    act(() => {
      second.result.current(['c', 'b', 'a']);
    });

    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(api.agentSaves).toHaveLength(2);
    });
    expect(shown.result.current).toEqual(['c', 'b', 'a']);

    await act(async () => {
      api.release.shift()?.();
      await Promise.resolve();
    });
    // Back to the list as given once the newest save settled.
    await waitFor(() => {
      expect(shown.result.current).toEqual(['a', 'b', 'c']);
    });
    expect(api.agentSaves).toEqual([
      ['b', 'a', 'c'],
      ['c', 'b', 'a'],
    ]);
  });
});

describe('useSaveAgentOrder', () => {
  it('drops a queued save once another account has signed in', async () => {
    api.hold = true;
    const { result } = renderHook(() => useSaveAgentOrder(), { wrapper });

    act(() => {
      result.current(['a', 'b']);
    });
    await waitFor(() => {
      expect(api.agentSaves).toHaveLength(1);
    });
    act(() => {
      result.current(['b', 'a']);
    });
    signIn('u2');
    act(() => {
      api.release.shift()?.();
    });

    await waitFor(() => {
      expect(api.release).toHaveLength(0);
    });
    // Neither the first answer nor the queued second save touch the new account.
    expect(api.agentSaves).toEqual([['a', 'b']]);
    expect(client.getQueryData(queryKeys.agents())).toBeUndefined();
  });

  it('reverts a failed save, refetches the agents and says so', async () => {
    const refetch = vi.spyOn(client, 'invalidateQueries');
    api.fail = true;
    const { result } = renderHook(() => useSaveAgentOrder(), { wrapper });

    act(() => {
      result.current(['b', 'a']);
    });

    await waitFor(() => {
      expect(errorToasts()).toEqual(['Reorder failed — reverted.']);
    });
    expect(refetch).toHaveBeenCalledWith({ queryKey: queryKeys.agents() });
  });
});
