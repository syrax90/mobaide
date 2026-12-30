/**
 * Dev-server previews (PROTOCOL.md "Dev-server preview"). The grant routes
 * are agent routes: an enrolled device sends them on the request channel like
 * every other agent call. The launch route is the relay's own, under
 * `/api/preview/`, and takes the mobile token of that agent.
 */
import { getAgentToken, prepareAgentToken } from './auth';
import type { components } from './generated/central-server';
import { createAgentClient } from './clients';
import { ApiError, toApiError } from './errors';
import {
  previewGrantSchema,
  previewLaunchResponseSchema,
  previewsResponseSchema,
  type PreviewGrant,
  type PreviewLaunchResponse,
  type PreviewsResponse,
} from '../protocol/dto/previews';
import { agentSettingsSchema, type AgentSettings } from '../protocol/dto/agentSettings';

function unreadable(): Error {
  return new Error('Unreadable preview answer.');
}

export async function getPreviews(
  agentId: string,
  sessionId: string | null,
  signal?: AbortSignal,
): Promise<PreviewsResponse> {
  const { data, error, response } = await createAgentClient(agentId).GET('/api/previews', {
    params: { query: sessionId === null ? {} : { session_id: sessionId } },
    ...(signal === undefined ? {} : { signal }),
  });
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  const decoded = previewsResponseSchema.safeParse(data);
  if (!decoded.success) throw unreadable();
  return decoded.data;
}

/** Opens a grant for `port`, or answers the one that is open already. */
export async function createPreview(
  agentId: string,
  port: number,
  sessionId: string | null,
): Promise<PreviewGrant> {
  const { data, error, response } = await createAgentClient(agentId).POST('/api/previews', {
    body: { port, session_id: sessionId },
  });
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  const decoded = previewGrantSchema.safeParse(data);
  if (!decoded.success) throw unreadable();
  return decoded.data;
}

export async function deletePreview(agentId: string, grantId: string): Promise<void> {
  const { error, response } = await createAgentClient(agentId).DELETE('/api/previews/{grant_id}', {
    params: { path: { grant_id: grantId } },
  });
  if (error !== undefined || !response.ok) throw toApiError(response, error);
}

/**
 * A one-time launch link for this device. The relay waits up to 5 s for a
 * grant that was just made. The answer is never stored or logged: the link
 * opens the preview once, within 60 s.
 */
export async function launchPreview(
  agentId: string,
  grantId: string,
  path: string | null,
): Promise<PreviewLaunchResponse> {
  await prepareAgentToken(agentId);
  const token = getAgentToken(agentId);
  const url =
    `/api/preview/agents/${encodeURIComponent(agentId)}` +
    `/grants/${encodeURIComponent(grantId)}/launch`;
  const response = await fetch(url, {
    method: 'POST',
    headers: {
      Accept: 'application/json',
      'Content-Type': 'application/json',
      ...(token === null ? {} : { Authorization: `Bearer ${token}` }),
    },
    body: JSON.stringify({ path } satisfies components['schemas']['PreviewLaunchRequest']),
    credentials: 'omit',
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) throw toApiError(response, body);
  const decoded = previewLaunchResponseSchema.safeParse(body);
  if (!decoded.success) throw unreadable();
  return decoded.data;
}

/**
 * "Allow previews" for every client of the agent. Turning it off closes every
 * preview. A browser never sends `accept_unencrypted: true`: in strict mode
 * only an enrolled phone or a person at the computer can allow previews.
 */
export async function setPreviewsAllowed(agentId: string, allowed: boolean): Promise<AgentSettings> {
  const { data, error, response } = await createAgentClient(agentId).PUT(
    '/api/agent/settings/previews',
    { body: { allowed, accept_unencrypted: false } },
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  const decoded = agentSettingsSchema.safeParse(data);
  if (!decoded.success) throw new Error('Unreadable agent settings.');
  return decoded.data;
}

/**
 * The `code` of a preview refusal. The agent and the relay send
 * `{"detail": {"code", "message"}}`; a refusal that only carries a string
 * `detail` (the strict-mode answer of the secure channel layer) has none.
 */
export function previewErrorCode(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  if (typeof detail === 'object' && detail !== null && !Array.isArray(detail)) {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === 'string') return code;
  }
  if (typeof detail === 'string' && /^[a-z_]+$/.test(detail)) return detail;
  return null;
}
