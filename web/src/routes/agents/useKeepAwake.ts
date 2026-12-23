import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchAgentCapabilities } from '../../api/agentCapabilities';
import {
  getAgentSettings,
  removeAntigravityKey,
  saveAntigravityKey,
  setAntigravityUseFor,
  setKeepAwake,
} from '../../api/agentSettingsRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import type { AgentSettings } from '../../protocol/dto/agentSettings';
import { setPreviewsAllowed } from '../../api/previewRepository';
import {
  antigravityKeyCapability,
  keepAwakeCapability,
  previewsSettingCapability,
} from '../../protocol/dto/agentVersion';
import { unreachablePoll } from '../../voice/useVoiceStatus';

/** Re-probed no more often than this: a capability only moves on an agent update. */
const CAPABILITIES_STALE_MS = 5 * 60_000;

/** `capabilities.agent_settings.keep_awake`, from the cached `/api/version` probe. */
export function useKeepAwakeCapability(agentId: string) {
  return useQuery({
    queryKey: queryKeys.agentCapabilities(agentId),
    queryFn: () => fetchAgentCapabilities(agentId),
    staleTime: CAPABILITIES_STALE_MS,
    select: keepAwakeCapability,
    // Nothing tells a failed probe that the agent is back: ask again by itself.
    refetchInterval: (query) => unreachablePoll(query.state),
    meta: { silent: true },
  });
}

/** `capabilities.agent_settings.antigravity_key` with the `antigravity` CLI installed. */
export function useAntigravityKeyCapability(agentId: string) {
  return useQuery({
    queryKey: queryKeys.agentCapabilities(agentId),
    queryFn: () => fetchAgentCapabilities(agentId),
    staleTime: CAPABILITIES_STALE_MS,
    select: antigravityKeyCapability,
    refetchInterval: (query) => unreachablePoll(query.state),
    meta: { silent: true },
  });
}

/** `capabilities.agent_settings.previews`: the agent has the "Allow previews" switch. */
export function usePreviewsSettingCapability(agentId: string) {
  return useQuery({
    queryKey: queryKeys.agentCapabilities(agentId),
    queryFn: () => fetchAgentCapabilities(agentId),
    staleTime: CAPABILITIES_STALE_MS,
    select: previewsSettingCapability,
    refetchInterval: (query) => unreachablePoll(query.state),
    meta: { silent: true },
  });
}

/**
 * The agent's settings. Kept fresh by `agent_settings.changed`, which needs
 * the agent events channel open (`useAgentEvents`).
 */
export function useAgentSettings(agentId: string, enabled: boolean) {
  return useQuery({
    ...wsBackedQueryOptions,
    queryKey: queryKeys.agentSettings(agentId),
    queryFn: ({ signal }) => getAgentSettings(agentId, signal),
    enabled,
    refetchInterval: (query) => unreachablePoll(query.state),
    meta: { silent: true },
  });
}

/**
 * One write to the agent's settings, for every client of it. The agent
 * answers with the applied settings; a snapshot that arrived while the
 * request was in flight is newer and wins over the answer.
 */
function useAgentSettingsWrite<V, R extends AgentSettings>(
  agentId: string,
  write: (variables: V) => Promise<R>,
) {
  const queryClient = useQueryClient();
  const key = queryKeys.agentSettings(agentId);
  return useMutation({
    mutationFn: write,
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: key });
      return { before: queryClient.getQueryData<AgentSettings>(key) };
    },
    onSuccess: (next, _variables, context) => {
      if (queryClient.getQueryData<AgentSettings>(key) === context?.before) {
        // The save answer's `note` is for the one request, not the settings.
        const settings: Record<string, unknown> = { ...next };
        delete settings.note;
        queryClient.setQueryData<AgentSettings>(key, settings as AgentSettings);
      }
    },
    meta: { silent: true },
  });
}

/** Allows dev-server previews on the agent, or turns them off and closes every preview. */
export function usePreviewsAllowedSetting(agentId: string) {
  return useAgentSettingsWrite(agentId, (allowed: boolean) => setPreviewsAllowed(agentId, allowed));
}

/** Turns keep-awake on or off on the agent. */
export function useKeepAwakeSetting(agentId: string) {
  return useAgentSettingsWrite(agentId, (enabled: boolean) => setKeepAwake(agentId, enabled));
}

/**
 * Saves or replaces the Gemini API key. The key goes in through `readKey`,
 * not as the mutation's variables: TanStack keeps the variables of a
 * mutation in its cache, and the key must not stay anywhere after the request.
 */
export function useAntigravityKeySave(agentId: string) {
  return useAgentSettingsWrite(agentId, (readKey: () => string) =>
    saveAntigravityKey(agentId, readKey()),
  );
}

export function useAntigravityKeyRemove(agentId: string) {
  return useAgentSettingsWrite(agentId, () => removeAntigravityKey(agentId));
}

/** Sends the full set of switches that should be on. */
export function useAntigravityUseFor(agentId: string) {
  return useAgentSettingsWrite(agentId, (useFor: readonly string[]) =>
    setAntigravityUseFor(agentId, useFor),
  );
}
