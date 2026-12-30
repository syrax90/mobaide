/**
 * Dev-server previews (PROTOCOL.md "Dev-server preview"), pinned by
 * `tests/protocol_fixtures/dto/agent/Preview*.json` and
 * `tests/protocol_fixtures/dto/central/PreviewLaunchResponse.json`. The grant
 * list also arrives as the `previews.changed` event, so it has a Zod mirror
 * rather than only the generated types.
 */
import { z } from 'zod';
import { optionalWireString } from '../wireSchema';

/** Why previews are off on an agent. An open vocabulary: an unknown value still means "off". */
export const PREVIEWS_OFF_REASON = {
  strictMode: 'strict_mode',
  previewsOff: 'previews_off',
  relayUnsupported: 'relay_unsupported',
} as const;

/** The user's permission to preview one loopback port. Times are ISO 8601, UTC. */
export const previewGrantSchema = z.looseObject({
  id: z.string(),
  port: z.number(),
  session_id: optionalWireString(),
  created_at: z.string(),
  last_used_at: optionalWireString(),
  expires_at: z.string(),
});

/** A port that a process of the session listens on: a hint, never a grant. */
export const previewCandidateSchema = z.looseObject({
  port: z.number(),
  process_name: z.string(),
  session_id: z.string(),
});

/** `previews.changed`: sent when a grant opens or closes and when `enabled` or `reason` changes. */
export const previewsChangedSchema = z.looseObject({
  enabled: z.boolean(),
  reason: optionalWireString(),
  grants: z.array(previewGrantSchema),
});

/** `GET /api/previews`: the grants of the whole agent, the candidates of the named session. */
export const previewsResponseSchema = previewsChangedSchema.extend({
  candidates: z.array(previewCandidateSchema),
});

/** The relay's one-time launch link: it works once, within `expires_in` seconds. */
export const previewLaunchResponseSchema = z.looseObject({
  url: z.string(),
  expires_in: z.number(),
});

export type PreviewGrant = z.infer<typeof previewGrantSchema>;
export type PreviewCandidate = z.infer<typeof previewCandidateSchema>;
export type PreviewsChanged = z.infer<typeof previewsChangedSchema>;
export type PreviewsResponse = z.infer<typeof previewsResponseSchema>;
export type PreviewLaunchResponse = z.infer<typeof previewLaunchResponseSchema>;
