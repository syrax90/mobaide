/**
 * The custom agent types of one computer (PROTOCOL.md "Custom agent types on
 * the agent"): the client reads the computer's own list, and
 * `custom_agent_types.changed` keeps it fresh. A computer without
 * `capabilities.custom_agent_types.local` has no list to show until its
 * Mobaide is updated.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchAgentCapabilities } from '../../api/agentCapabilities';
import {
  listAgentCustomAgentTypes,
  type CustomAgentType,
} from '../../api/customAgentTypeRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { customAgentTypesLocal, type AgentVersionInfo } from '../../protocol/dto/agentVersion';

/**
 * `agent`: the computer keeps its own list. `updateNeeded`: its Mobaide is
 * too old for one. `unknown`: the probe has not answered, or it failed.
 */
export type CustomTypesScope = 'agent' | 'updateNeeded' | 'unknown';

export interface CustomTypesView {
  scope: CustomTypesScope;
  /** `undefined` while the list is not loaded, and for a computer without one. */
  types: readonly CustomAgentType[] | undefined;
}

const CAPABILITIES_STALE_MS = 5 * 60_000;

export interface CustomTypesOptions {
  /**
   * The `/api/version` answer that the caller already holds (the wizard
   * re-probes on each visit). Without it, a small query of its own asks; it
   * shares the request and the fresh answer of the capabilities query, so a
   * screen still probes once.
   */
  probe?: { data: AgentVersionInfo | undefined };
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

  const local =
    probe !== undefined
      ? probe.data === undefined
        ? undefined
        : customAgentTypesLocal(probe.data)
      : support.data;
  const scope: CustomTypesScope =
    local === undefined ? 'unknown' : local ? 'agent' : 'updateNeeded';

  const agentTypes = useQuery({
    queryKey: queryKeys.agentCustomAgentTypes(agentId),
    queryFn: () => listAgentCustomAgentTypes(agentId),
    enabled: active && scope === 'agent',
    ...wsBackedQueryOptions,
  });
  return { scope, types: scope === 'agent' ? agentTypes.data?.types : undefined };
}
