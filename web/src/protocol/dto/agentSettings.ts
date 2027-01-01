/**
 * `AgentSettingsResponse` — the body of `GET /api/agent/settings` and of
 * every settings write, and the payload of the `agent_settings.changed` agent
 * event. Pinned by `tests/protocol_fixtures/dto/agent/AgentSettingsResponse.json`.
 *
 * The event arrives untyped on the socket, so this Zod mirror is the one
 * decoder for both. `keep_awake.state` is an open vocabulary: a value this
 * client does not know reads as "not active", never as a parse failure.
 */
import { z } from 'zod';
import { optionalWireString } from '../wireSchema';

export const keepAwakeStatusSchema = z.looseObject({
  enabled: z.boolean(),
  state: z.string(),
  message: optionalWireString(),
});

/** The switches of the Antigravity Gemini API key, in the order clients show them. */
export const ANTIGRAVITY_KEY_USES = ['chat', 'terminal', 'auto_scan', 'voice_cleanup'] as const;
export type AntigravityKeyUse = (typeof ANTIGRAVITY_KEY_USES)[number];

/**
 * `antigravity` (Delta 2026-12-05). `use_for` keeps every string, also one
 * this client does not know: the UI ignores it, and a write sends it back, so
 * a switch a newer agent added stays as it was.
 */
export const antigravityKeyStatusSchema = z.looseObject({
  key_saved: z.boolean(),
  use_for: z
    .array(z.unknown())
    .transform((values) => values.filter((value): value is string => typeof value === 'string')),
});

/** `previews`: the "Allow previews" switch of dev-server previews. */
export const previewsSettingsSchema = z.looseObject({
  allowed: z.boolean(),
});

/** `continue_interrupted_chats`: the "Continue interrupted chats after a restart" switch. */
export const continueInterruptedChatsSchema = z.looseObject({
  enabled: z.boolean(),
});

export const agentSettingsSchema = z.looseObject({
  keep_awake: keepAwakeStatusSchema,
  /** Absent (an agent from before the delta) or null (no key store) both read as `undefined`. */
  antigravity: antigravityKeyStatusSchema.nullish().transform((value) => value ?? undefined),
  /** Absent (an older agent) or null (an agent without previews) both read as `undefined`. */
  previews: previewsSettingsSchema.nullish().transform((value) => value ?? undefined),
  /** Absent (an older agent) or null (an agent that does not reopen chats) both read as `undefined`. */
  continue_interrupted_chats: continueInterruptedChatsSchema
    .nullish()
    .transform((value) => value ?? undefined),
});

/** `PUT /api/agent/settings/antigravity_key`: the settings, plus a note when Google could not check the key. */
export const antigravityKeySaveResponseSchema = agentSettingsSchema.extend({
  note: optionalWireString(),
});

export type KeepAwakeStatus = z.infer<typeof keepAwakeStatusSchema>;
export type AntigravityKeyStatus = z.infer<typeof antigravityKeyStatusSchema>;
export type PreviewsSettings = z.infer<typeof previewsSettingsSchema>;
export type ContinueInterruptedChats = z.infer<typeof continueInterruptedChatsSchema>;
export type AgentSettings = z.infer<typeof agentSettingsSchema>;
export type AntigravityKeySaveResponse = z.infer<typeof antigravityKeySaveResponseSchema>;

export const KEEP_AWAKE_STATE = {
  off: 'off',
  active: 'active',
  failed: 'failed',
  unsupported: 'unsupported',
} as const;
