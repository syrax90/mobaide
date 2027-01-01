/**
 * `previews.changed`, applied straight to the query cache.
 *
 * The payload holds the agent's whole grant list, `enabled` and `reason`
 * (sent after each grant opens or closes, when the state changes, and in the
 * snapshot of each new events connection). Every `previews` entry of the
 * agent takes it; each keeps the port hints of its own session, which only
 * the GET reads.
 */
import type { QueryClient } from '@tanstack/react-query';
import { getPreviews } from '../api/previewRepository';
import { queryKeys } from '../lib/queryKeys';
import {
  previewsChangedSchema,
  type PreviewsChanged,
  type PreviewsResponse,
} from '../protocol/dto/previews';

/** The last `previews.changed` of each agent, per cache. */
const lastEvent = new WeakMap<QueryClient, Map<string, PreviewsChanged>>();
const listeners = new Set<() => void>();

/** Why the agent says previews are off; `undefined` while they are on or before its first event. */
export function lastPreviewsReason(client: QueryClient, agentId: string): string | undefined {
  return lastEvent.get(client)?.get(agentId)?.reason;
}

export function subscribePreviewsReason(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function withEvent(answer: PreviewsResponse, event: PreviewsChanged): PreviewsResponse {
  const { enabled, reason, grants } = event;
  return { ...answer, enabled, reason, grants, candidates: enabled ? answer.candidates : [] };
}

export function applyPreviewsSnapshot(
  client: QueryClient,
  agentId: string,
  payload: unknown,
): 'applied' | 'dropped' {
  const decoded = previewsChangedSchema.safeParse(payload);
  if (!decoded.success) return 'dropped';
  const event = decoded.data;
  const byAgent = lastEvent.get(client) ?? new Map<string, PreviewsChanged>();
  byAgent.set(agentId, event);
  lastEvent.set(client, byAgent);
  listeners.forEach((listener) => {
    listener();
  });
  client.setQueriesData<PreviewsResponse>(
    { queryKey: queryKeys.previewsOfAgent(agentId) },
    (current) => (current === undefined ? undefined : withEvent(current, event)),
  );
  return 'applied';
}

/**
 * `GET /api/previews` for the cache. A `previews.changed` that arrives while
 * the GET runs is newer than its answer, so its grants win (Android and iOS
 * `PreviewRepository` do the same).
 */
export async function readPreviews(
  client: QueryClient,
  agentId: string,
  sessionId: string | null,
  signal?: AbortSignal,
): Promise<PreviewsResponse> {
  const before = lastEvent.get(client)?.get(agentId);
  const answer = await getPreviews(agentId, sessionId, signal);
  const after = lastEvent.get(client)?.get(agentId);
  return after !== undefined && after !== before ? withEvent(answer, after) : answer;
}
