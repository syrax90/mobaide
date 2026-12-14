/**
 * Payload shapes carried by the user-scoped events channel (`ws/user-events`).
 *
 * Pinned by `tests/protocol_fixtures/dto/central/{TemplateDto,
 * TemplateDeletedPayload,CustomAgentTypeDto,CustomTypeDeletedPayload,
 * FirstAgentPairedPayload}.json`.
 * `agent.status_changed`, `session.attention` and `session.attention_cleared`
 * have no fixture file; their shapes come from PROTOCOL.md and the Android/iOS
 * payload structs.
 */
import { z } from 'zod';
import { optionalWireString } from '../wireSchema';

export const agentStatusChangedSchema = z.looseObject({
  agent_id: z.string(),
  online: z.boolean(),
  /**
   * On `online: true` only, and after each mode change. The event refetches
   * the agent list, which carries the value; a value that is not a boolean is
   * ignored rather than dropping the event.
   */
  strict_mode: z.boolean().optional().catch(undefined),
});

export const templateSchema = z.looseObject({
  template_id: z.string(),
  name: z.string(),
  body: z.string(),
  is_favorite: z.boolean(),
  last_used_at: optionalWireString(),
  created_at: z.string(),
  updated_at: z.string(),
  version: z.number(),
});

export const templateDeletedSchema = z.looseObject({
  template_id: z.string(),
  version: z.number(),
  updated_at: z.string(),
});

export const customAgentTypeSchema = z.looseObject({
  /** 12 lowercase hex chars; the session kind is `custom_` + this id. */
  id: z.string(),
  name: z.string(),
  command: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
});

/** Tombstone for `custom_type.deleted` — the key is `id`, not `type_id`. */
export const customTypeDeletedSchema = z.looseObject({
  id: z.string(),
});

/**
 * Slim attention notice (proto-v6 addition), not the full session wire dict.
 * `agent_id` is stamped by the server from the authenticated tunnel.
 *
 * Only a wake notice (PROTOCOL.md "Secure channel alerts"): the alert text
 * never comes from it. `title`, `project_name`, `exit_reason`, `kind` and
 * `kind_label` are still decoded because older agents send them, but the
 * client reads them from the agent's session row (`attentionNotifications.ts`).
 */
export const sessionAttentionSchema = z.looseObject({
  session_id: z.string(),
  reason: z.string(),
  title: optionalWireString(),
  project_name: optionalWireString(),
  exit_reason: optionalWireString(),
  kind: optionalWireString(),
  kind_label: optionalWireString(),
  agent_id: optionalWireString(),
  /** The chat request the alert is about; never its title (see PROTOCOL.md). */
  request_id: optionalWireString(),
  /** That request's ACP tool kind (`execute`, `edit`, …). */
  request_tool_kind: optionalWireString(),
});

/**
 * The attention a `session.attention` announced is over: answered, or its
 * session is gone. `agent_id` is stamped by the server, as above.
 */
export const sessionAttentionClearedSchema = z.looseObject({
  session_id: z.string(),
  agent_id: optionalWireString(),
});

/**
 * Sent once per account, when the relay stamps `users.first_paired_at` on the
 * first-ever pairing. The mobile apps log their Firebase `agent_paired`
 * conversion off it; the web client only refetches the agent list.
 */
export const firstAgentPairedSchema = z.looseObject({
  agent_id: z.string(),
});

/**
 * The account's order of the create-session mode picker: `session_mode_order
 * .updated`, and the body `GET`/`PUT /api/session-mode-order` answer with.
 * `order` names mode ids top to bottom (empty = default order); `version`
 * grows on every change, so a push older than the cache is dropped.
 */
export const sessionModeOrderSchema = z.looseObject({
  order: z.array(z.string()),
  version: z.number(),
  updated_at: optionalWireString(),
});

/**
 * `agent_order.updated`: every agent of the account in the user's new order,
 * after a `PUT /api/agents/order` on any device.
 */
export const agentOrderUpdatedSchema = z.looseObject({
  agent_ids: z.array(z.string()),
});

export type Template = z.infer<typeof templateSchema>;
export type CustomAgentType = z.infer<typeof customAgentTypeSchema>;
export type AgentStatusChanged = z.infer<typeof agentStatusChangedSchema>;
export type SessionAttention = z.infer<typeof sessionAttentionSchema>;
export type FirstAgentPaired = z.infer<typeof firstAgentPairedSchema>;
export type SessionModeOrder = z.infer<typeof sessionModeOrderSchema>;
