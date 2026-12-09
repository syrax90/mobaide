/**
 * Custom-agent-type wire shapes, pinned by
 * `tests/protocol_fixtures/dto/central/CreateCustomAgentTypeRequest.json` and
 * the agent's own list (PROTOCOL.md "Custom agent types on the agent"):
 * `dto/agent/CustomAgentTypesResponse.json`, `CustomAgentTypeImportRequest.json`
 * and `CustomAgentTypeImportResponse.json`.
 *
 * `z.strictObject` for the same reason as `./sessionCreate`: requests, so an
 * unexpected key is a bug on this side rather than a newer server. The answers
 * are `z.looseObject`, like every other inbound shape.
 */
import { z } from 'zod';
import { customAgentTypeSchema } from './userEvents';

/** `central_server/custom_agent_types/models.py::MAX_TYPE_NAME`. */
export const MAX_TYPE_NAME_LENGTH = 60;
/** `central_server/custom_agent_types/models.py::MAX_TYPE_COMMAND`. */
export const MAX_TYPE_COMMAND_LENGTH = 1000;

/**
 * Server-side these limits are Pydantic `max_length`, which counts **code
 * points**. `String.length` counts UTF-16 units, so it double-counts astral
 * characters and would reject a name the server accepts. Android uses
 * `codePointCount` and iOS `unicodeScalars.count` for the same reason.
 */
export function codePointLength(value: string): number {
  return [...value].length;
}

const typeText = (max: number) =>
  z
    .string()
    .transform((value) => value.trim())
    .refine((value) => value !== '', { error: 'must not be blank' })
    .refine((value) => !value.includes('\u0000'), { error: 'must not contain NUL characters' })
    .refine((value) => codePointLength(value) <= max, {
      error: `must be at most ${String(max)} characters`,
    });

export const createCustomAgentTypeRequestSchema = z.strictObject({
  name: typeText(MAX_TYPE_NAME_LENGTH),
  command: typeText(MAX_TYPE_COMMAND_LENGTH),
});

export type CreateCustomAgentTypeRequestWire = z.infer<
  typeof createCustomAgentTypeRequestSchema
>;

/** The most types one computer keeps, and so the most one import carries. */
export const MAX_TYPES_PER_COMPUTER = 20;

/** 12 lowercase hex characters; the session kind of the type is `custom_` + this ID. */
export const CUSTOM_TYPE_ID_PATTERN = /^[0-9a-f]{12}$/;

/**
 * `GET /api/custom-agent-types` on the agent, and the payload of its
 * `custom_agent_types.changed` event. `import_done`: the one-time import from
 * the account list was answered (imported or skipped) on this computer.
 */
export const agentCustomAgentTypesSchema = z.looseObject({
  types: z.array(customAgentTypeSchema),
  import_done: z.boolean(),
});

export type AgentCustomAgentTypesWire = z.infer<typeof agentCustomAgentTypesSchema>;

/**
 * `POST /api/custom-agent-types/import`. The types of the account list that the
 * user selected, with their IDs; an empty list is a skip.
 */
export const customAgentTypeImportRequestSchema = z.strictObject({
  types: z
    .array(
      z.strictObject({
        id: z.string().regex(CUSTOM_TYPE_ID_PATTERN),
        name: z.string(),
        command: z.string(),
      }),
    )
    .max(MAX_TYPES_PER_COMPUTER),
});

export type CustomAgentTypeImportRequestWire = z.infer<typeof customAgentTypeImportRequestSchema>;

/**
 * The import's answer: the computer's whole list after the import, the IDs it
 * took, and each one it skipped with the reason (`exists`, `name_taken`,
 * `limit`, `invalid`, or a reason a newer agent added).
 */
export const customAgentTypeImportResponseSchema = z.looseObject({
  types: z.array(customAgentTypeSchema),
  import_done: z.boolean(),
  imported: z.array(z.string()),
  skipped: z.array(
    z.looseObject({
      id: z.string(),
      reason: z.string(),
    }),
  ),
});

export type CustomAgentTypeImportResponseWire = z.infer<typeof customAgentTypeImportResponseSchema>;
