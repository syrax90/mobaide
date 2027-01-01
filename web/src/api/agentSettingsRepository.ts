/**
 * The agent's own settings (`/api/agent/settings`, PROTOCOL.md "keep the
 * computer awake"). Decoded through the Zod mirror in
 * `protocol/dto/agentSettings.ts`, because the same body arrives as the
 * `agent_settings.changed` event.
 */
import { createAgentClient } from './clients';
import { toApiError } from './errors';
import {
  agentSettingsSchema,
  antigravityKeySaveResponseSchema,
  type AgentSettings,
  type AntigravityKeySaveResponse,
  type AntigravityKeyUse,
} from '../protocol/dto/agentSettings';

function decode(body: unknown): AgentSettings {
  const decoded = agentSettingsSchema.safeParse(body);
  if (!decoded.success) throw new Error('Unreadable agent settings.');
  return decoded.data;
}

export async function getAgentSettings(agentId: string, signal?: AbortSignal): Promise<AgentSettings> {
  const { data, error, response } = await createAgentClient(agentId).GET(
    '/api/agent/settings',
    signal === undefined ? {} : { signal },
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  return decode(data);
}

/**
 * Keep the agent's computer awake, or let it sleep again, for every client of
 * the agent. The agent applies it before it answers; a failure to apply comes
 * back as `keep_awake.state`, not as an error.
 */
export async function setKeepAwake(agentId: string, enabled: boolean): Promise<AgentSettings> {
  const { data, error, response } = await createAgentClient(agentId).PUT(
    '/api/agent/settings/keep_awake',
    { body: { enabled } },
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  return decode(data);
}

/**
 * Let the chats whose turn a restart of the agent cut continue by themselves,
 * or make them wait for the user.
 */
export async function setContinueInterruptedChats(
  agentId: string,
  enabled: boolean,
): Promise<AgentSettings> {
  const { data, error, response } = await createAgentClient(agentId).PUT(
    '/api/agent/settings/continue_interrupted_chats',
    { body: { enabled } },
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  return decode(data);
}

/**
 * Save or replace the Gemini API key for Antigravity. The agent asks Google
 * first (up to about 10 s); `400 invalid_key` carries Google's reason in
 * `detail.message`. Never log `apiKey`.
 */
export async function saveAntigravityKey(
  agentId: string,
  apiKey: string,
): Promise<AntigravityKeySaveResponse> {
  const { data, error, response } = await createAgentClient(agentId).PUT(
    '/api/agent/settings/antigravity_key',
    { body: { api_key: apiKey } },
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  const decoded = antigravityKeySaveResponseSchema.safeParse(data);
  if (!decoded.success) throw new Error('Unreadable agent settings.');
  return decoded.data;
}

/** Remove the Gemini API key. Every switch turns off. */
export async function removeAntigravityKey(agentId: string): Promise<AgentSettings> {
  const { data, error, response } = await createAgentClient(agentId).DELETE(
    '/api/agent/settings/antigravity_key',
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  return decode(data);
}

/**
 * Where Antigravity uses the key. The list replaces the set: it names every
 * switch that should be on. `409 no_key` while no key is saved.
 */
export async function setAntigravityUseFor(
  agentId: string,
  useFor: readonly string[],
): Promise<AgentSettings> {
  const { data, error, response } = await createAgentClient(agentId).PUT(
    '/api/agent/settings/antigravity_use_for',
    // Strings a newer agent sent are passed back as they came.
    { body: { use_for: [...useFor] as AntigravityKeyUse[] } },
  );
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  return decode(data);
}
