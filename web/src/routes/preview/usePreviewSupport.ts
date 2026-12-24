import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSyncExternalStore } from 'react';
import { fetchAgentCapabilities } from '../../api/agentCapabilities';
import { useServerInfo } from '../../api/useServerInfo';
import { queryKeys } from '../../lib/queryKeys';
import {
  previewCapability,
  previewsStrictCapability,
  type AgentVersionInfo,
} from '../../protocol/dto/agentVersion';
import {
  lastPreviewsReason,
  readPreviews,
  subscribePreviewsReason,
} from '../../realtime/previewsCache';
import { unreachablePoll } from '../../voice/useVoiceStatus';

/** Re-probed no more often than this: a capability only moves on an agent update. */
const CAPABILITIES_STALE_MS = 5 * 60_000;

/** The port hints are read again this often while the dialog is open: no event names a new listener. */
const CANDIDATES_POLL_MS = 5_000;

export interface AgentPreviewSupport {
  offered: boolean;
  /** The user can allow previews in strict mode; without it they stay off there. */
  strictOptIn: boolean;
}

const agentPreviewSupport = (info: AgentVersionInfo): AgentPreviewSupport => ({
  offered: previewCapability(info),
  strictOptIn: previewsStrictCapability(info),
});

/**
 * Whether previews can be offered for one agent: the relay's
 * `capabilities.preview` (the menu entry) and the agent's (the dialog's
 * lists and the chat link choice).
 */
export function usePreviewSupport(agentId: string) {
  const server = useServerInfo();
  const relay = server.data?.preview === true;
  const agent = useQuery({
    queryKey: queryKeys.agentCapabilities(agentId),
    queryFn: () => fetchAgentCapabilities(agentId),
    staleTime: CAPABILITIES_STALE_MS,
    select: agentPreviewSupport,
    enabled: relay,
    // Nothing tells a failed probe that the agent is back: ask again by itself.
    refetchInterval: (query) => unreachablePoll(query.state),
    meta: { silent: true },
  });
  return { relay, agent };
}

/** The `reason` of the agent's last `previews.changed`, without a read of the list. */
export function usePreviewsReason(agentId: string): string | undefined {
  const client = useQueryClient();
  return useSyncExternalStore(subscribePreviewsReason, () => lastPreviewsReason(client, agentId));
}

/**
 * The agent's grants and the session's port hints. `previews.changed` keeps
 * the grants fresh (it needs the agent events channel, which the session
 * screens and the agent settings hold); the hints are polled while the dialog
 * is open. Without a session there are no hints, so nothing is polled.
 */
export function usePreviews(agentId: string, sessionId: string | null, enabled: boolean) {
  const client = useQueryClient();
  return useQuery({
    queryKey: queryKeys.previews(agentId, sessionId),
    queryFn: ({ signal }) => readPreviews(client, agentId, sessionId, signal),
    enabled,
    staleTime: 0,
    refetchInterval: (query) =>
      query.state.data?.enabled === true && sessionId !== null
        ? CANDIDATES_POLL_MS
        : unreachablePoll(query.state),
    meta: { silent: true },
  });
}
