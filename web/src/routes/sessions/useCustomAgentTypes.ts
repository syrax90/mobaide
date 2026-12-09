/**
 * The custom agent types that apply to one computer (PROTOCOL.md "Custom agent
 * types on the agent").
 *
 * An agent with `capabilities.custom_agent_types.local` keeps its own list:
 * the client reads it from that agent, and `custom_agent_types.changed` keeps
 * it fresh. Any other agent uses the account list on the relay, as before, kept
 * fresh by the `custom_type.*` user events.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchAgentCapabilities } from '../../api/agentCapabilities';
import {
  listAgentCustomAgentTypes,
  listCustomAgentTypes,
  type CustomAgentType,
} from '../../api/customAgentTypeRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { customAgentTypesLocal, type AgentVersionInfo } from '../../protocol/dto/agentVersion';
import { useSecureChannelStore } from '../../securechannel/runtime';

/**
 * `agent`: the computer's own list. `account`: the relay's list (an older
 * agent, or a probe that failed). `unknown`: the probe has not answered yet,
 * or it failed for a computer with a pinned key.
 */
export type CustomTypesScope = 'agent' | 'account' | 'unknown';

export interface CustomTypesView {
  scope: CustomTypesScope;
  /** `undefined` while the list of the scope is not loaded, and while the scope is unknown. */
  types: readonly CustomAgentType[] | undefined;
  /** Scope `agent` only: whether the one-time import was answered on this computer. */
  importDone: boolean | undefined;
}

const CAPABILITIES_STALE_MS = 5 * 60_000;

export interface CustomTypesOptions {
  /**
   * The `/api/version` answer that the caller already holds (the wizard
   * re-probes on each visit). Without it, a small query of its own asks; it
   * shares the request and the fresh answer of the capabilities query, so a
   * screen still probes once.
   */
  probe?: { data: AgentVersionInfo | undefined; pending: boolean };
  /** `false`: ask nothing, and serve only what the cache holds. */
  enabled?: boolean;
}

export function useCustomAgentTypes(
  agentId: string,
  options: CustomTypesOptions = {},
): CustomTypesView {
  const { probe, enabled = true } = options;
  const queryClient = useQueryClient();
  const active = enabled && agentId !== '';
  const support = useQuery({
    queryKey: queryKeys.agentCustomTypesSupport(agentId),
    queryFn: async () =>
      customAgentTypesLocal(
        await queryClient.fetchQuery({
          queryKey: queryKeys.agentCapabilities(agentId),
          queryFn: () => fetchAgentCapabilities(agentId),
          staleTime: CAPABILITIES_STALE_MS,
          // Not an observer: the wizard's entry keeps its short life.
          gcTime: 0,
        }),
      ),
    enabled: probe === undefined && active,
    staleTime: CAPABILITIES_STALE_MS,
    initialData: () => {
      const info = queryClient.getQueryData<AgentVersionInfo>(queryKeys.agentCapabilities(agentId));
      return info === undefined ? undefined : customAgentTypesLocal(info);
    },
    initialDataUpdatedAt: () =>
      queryClient.getQueryState(queryKeys.agentCapabilities(agentId))?.dataUpdatedAt,
    meta: { silent: true },
  });

  // A failed probe falls back to the account list only for a computer with no
  // pinned key. For a pinned one the relay would name the computer's types
  // with its own list, so the types stay unknown.
  const pinned = useSecureChannelStore((state) => state.pinned.has(agentId));
  const failedScope: CustomTypesScope = pinned ? 'unknown' : 'account';

  let scope: CustomTypesScope;
  if (probe !== undefined) {
    scope =
      probe.data !== undefined
        ? customAgentTypesLocal(probe.data)
          ? 'agent'
          : 'account'
        : probe.pending
          ? 'unknown'
          : failedScope;
  } else if (support.data !== undefined) {
    scope = support.data ? 'agent' : 'account';
  } else {
    scope = support.isError ? failedScope : 'unknown';
  }

  const agentTypes = useQuery({
    queryKey: queryKeys.agentCustomAgentTypes(agentId),
    queryFn: () => listAgentCustomAgentTypes(agentId),
    enabled: active && scope === 'agent',
    ...wsBackedQueryOptions,
  });
  const accountTypes = useQuery({
    queryKey: queryKeys.customAgentTypes(),
    queryFn: listCustomAgentTypes,
    enabled: active && scope === 'account',
    ...wsBackedQueryOptions,
  });

  switch (scope) {
    case 'agent':
      return {
        scope,
        types: agentTypes.data?.types,
        importDone: agentTypes.data?.importDone,
      };
    case 'account':
      return { scope, types: accountTypes.data, importDone: undefined };
    case 'unknown':
      return { scope, types: undefined, importDone: undefined };
  }
}
