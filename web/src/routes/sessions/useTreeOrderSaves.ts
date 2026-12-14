/**
 * Saves of the order the user drags in the sessions panel and on the
 * Sessions screen: the agents (`PUT /api/agents/order`, per account) and
 * each agent's workspaces (`PATCH /api/projects/order`, on that agent).
 *
 * While a save runs, its order is held as an override over the cache (the
 * `routes/workspaces/reorder.ts` rule), so neither a refetch nor a push of
 * the old order snaps the tree back. The answer is written into the cache
 * and the override drops once the newest save settles. A failed save
 * refetches the list and says so. Saves of one list run one at a time, in
 * drop order, and a save that a later drop replaced is skipped; if it was
 * already sent, its failure is not shown.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { create } from 'zustand';
import { onlineFirst, reorderAgents, type Agent } from '../../api/agentRepository';
import { reorderWorkspaces, type WorkspaceInfo } from '../../api/workspaceRepository';
import { useSessionStore } from '../../auth/sessionStore';
import { queryKeys } from '../../lib/queryKeys';
import { useToastStore } from '../../stores/toastStore';
import { mergeWorkspaceOrder } from '../terminal/sessionsTree';
import { REORDER_FAILED } from '../workspaces/reorder';

interface OrderOverrides {
  /** The account's agent order a save is writing, or `null`. */
  agents: string[] | null;
  /** Per agent, the whole workspace order a save is writing. */
  workspaces: Readonly<Record<string, string[]>>;
  setAgents: (order: string[] | null) => void;
  setWorkspaces: (agentId: string, order: string[] | null) => void;
}

const useOrderOverrides = create<OrderOverrides>()((set) => ({
  agents: null,
  workspaces: {},
  setAgents: (agents) => {
    set({ agents });
  },
  setWorkspaces: (agentId, order) => {
    set((state) => {
      const workspaces = { ...state.workspaces };
      if (order === null) delete workspaces[agentId];
      else workspaces[agentId] = order;
      return { workspaces };
    });
  },
}));

function currentUserId(): string | null {
  return useSessionStore.getState().session?.userId ?? null;
}

/** `items` ranked by `order`; an item the order does not name goes last. */
function rankedBy<T>(items: readonly T[], order: readonly string[], keyOf: (item: T) => string): T[] {
  const rank = new Map(order.map((key, index) => [key, index]));
  return [...items].sort(
    (a, b) =>
      (rank.get(keyOf(a)) ?? Number.MAX_SAFE_INTEGER) - (rank.get(keyOf(b)) ?? Number.MAX_SAFE_INTEGER),
  );
}

/** The account's agents as the tree shows them: online first, a running save's order applied. */
export function useOrderedAgents(agents: readonly Agent[] | undefined): Agent[] | undefined {
  const override = useOrderOverrides((state) => state.agents);
  if (agents === undefined || override === null) return agents === undefined ? undefined : [...agents];
  return onlineFirst(rankedBy(agents, override, (agent) => agent.agentId));
}

/** `workspaces` in the order of a running save, if there is one. */
export function withWorkspaceOverride(
  workspaces: readonly WorkspaceInfo[] | undefined,
  override: readonly string[] | undefined,
): WorkspaceInfo[] {
  if (workspaces === undefined) return [];
  return override === undefined
    ? [...workspaces]
    : rankedBy(workspaces, override, (workspace) => workspace.name);
}

/** One agent's workspaces in its order, a running save's order applied. */
export function useOrderedWorkspaces(
  agentId: string,
  workspaces: readonly WorkspaceInfo[] | undefined,
): WorkspaceInfo[] {
  const override = useOrderOverrides((state) => state.workspaces[agentId]);
  return withWorkspaceOverride(workspaces, override);
}

/** Every agent's running workspace save, by agent ID. */
export function useWorkspaceOrderOverrides(): Readonly<Record<string, string[]>> {
  return useOrderOverrides((state) => state.workspaces);
}

/** Saves the account's whole agent order, first to last. */
export function useSaveAgentOrder(): (agentIds: string[]) => void {
  const queryClient = useQueryClient();
  // "Latest" is the shared override, not a ref: the panel mounts this hook
  // only while Reorder is open, so a save may outlive the copy that queued it.
  const isLatest = (agentIds: string[]) => useOrderOverrides.getState().agents === agentIds;
  const save = useMutation({
    // Also skipped once the account changed: the queued save would otherwise
    // write this account's order with the next account's token.
    mutationFn: ({ agentIds, userId }: { agentIds: string[]; userId: string | null }) =>
      isLatest(agentIds) && currentUserId() === userId
        ? reorderAgents(agentIds)
        : Promise.resolve(null),
    // A constant id: TanStack copies the current options into a pending
    // mutation on every render.
    scope: { id: 'agent-order' },
    onSuccess: (next, { userId }) => {
      if (next === null || currentUserId() !== userId) return;
      queryClient.setQueryData<Agent[]>(queryKeys.agents(), next);
    },
    onError: (_cause, { agentIds }) => {
      if (!isLatest(agentIds)) return;
      void queryClient.invalidateQueries({ queryKey: queryKeys.agents() });
      useToastStore.getState().show(REORDER_FAILED, 'error');
    },
    onSettled: (_data, _error, { agentIds }) => {
      if (isLatest(agentIds)) useOrderOverrides.getState().setAgents(null);
    },
  });
  return (agentIds) => {
    useOrderOverrides.getState().setAgents(agentIds);
    save.mutate({ agentIds, userId: currentUserId() });
  };
}

/**
 * Saves one agent's workspace order after the user dragged `moved` (some of
 * its workspaces, in their new order): the other workspaces keep their places.
 */
export function useSaveWorkspaceOrder(): (agentId: string, moved: string[]) => void {
  const queryClient = useQueryClient();
  // Per agent, "latest" is the shared override, which the panel and the
  // Sessions screen both read: a copy of this hook mounted after a drop must
  // build on that drop, and must not have its override cleared by an older copy.
  const pendingOf = (agentId: string): string[] | undefined =>
    useOrderOverrides.getState().workspaces[agentId];
  const save = useMutation({
    // The save carries its agent: the options of a pending mutation follow the
    // current render. It also carries the list it was sent against: a
    // snapshot with other content that lands meanwhile (a workspace added on
    // another device) is newer than the answer, so it wins. An equal snapshot
    // keeps the cached array, so it does not count.
    mutationFn: async ({ agentId, names }: { agentId: string; names: string[] }) => {
      if (pendingOf(agentId) !== names) return null;
      const before = queryClient.getQueryData<WorkspaceInfo[]>(queryKeys.workspaces(agentId));
      return { before, saved: await reorderWorkspaces(agentId, names) };
    },
    scope: { id: 'tree-workspace-order' },
    onSuccess: (result, { agentId }) => {
      if (result === null) return;
      const key = queryKeys.workspaces(agentId);
      if (queryClient.getQueryData<WorkspaceInfo[]>(key) !== result.before) return;
      queryClient.setQueryData<WorkspaceInfo[]>(key, result.saved);
    },
    onError: (_cause, { agentId, names }) => {
      if (pendingOf(agentId) !== names) return;
      void queryClient.invalidateQueries({ queryKey: queryKeys.workspaces(agentId) });
      useToastStore.getState().show(REORDER_FAILED, 'error');
    },
    onSettled: (_data, _error, { agentId, names }) => {
      if (pendingOf(agentId) === names) useOrderOverrides.getState().setWorkspaces(agentId, null);
    },
  });
  return (agentId, moved) => {
    const cached = queryClient.getQueryData<WorkspaceInfo[]>(queryKeys.workspaces(agentId));
    if (cached === undefined) return;
    // On top of a save still running, so two quick drops build on each other;
    // from the cached names, so a workspace created meanwhile is not dropped.
    const cachedNames = cached.map((workspace) => workspace.name);
    const pending = pendingOf(agentId);
    const base = pending === undefined ? cachedNames : rankedBy(cachedNames, pending, (name) => name);
    const names = mergeWorkspaceOrder(base, moved);
    if (names.every((name, index) => name === base[index])) return;
    useOrderOverrides.getState().setWorkspaces(agentId, names);
    save.mutate({ agentId, names });
  };
}
