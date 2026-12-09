/**
 * Custom agent types, on two axes.
 *
 * **The account list** on the central server. A type is launched by sending
 * `cli: "custom_<id>"` and nothing else: the relay looks the row up against the
 * authenticated owner and injects the stored command itself
 * (`central_server/relay/mobile_proxy.py::_resolve_custom_kind`).
 *
 * **The computer's own list** (PROTOCOL.md "Custom agent types on the agent"),
 * for an agent with `capabilities.custom_agent_types.local`. The agent finds the
 * command itself, so the type starts on the request channel too. These calls
 * take the agent API path: the request channel for a computer with a pinned
 * key, the proxy route otherwise. The launch request is the same
 * `cli: "custom_<id>"` on both axes.
 */
import type { components } from './generated/agent';
import { createAgentClient, relayClient } from './clients';
import { toApiError } from './errors';
import {
  agentCustomAgentTypesSchema,
  codePointLength,
  createCustomAgentTypeRequestSchema,
  CUSTOM_TYPE_ID_PATTERN,
  customAgentTypeImportRequestSchema,
  customAgentTypeImportResponseSchema,
  MAX_TYPE_COMMAND_LENGTH,
  MAX_TYPE_NAME_LENGTH,
} from '../protocol/dto/customAgentTypes';
import { customAgentTypeSchema } from '../protocol/dto/userEvents';

export { MAX_TYPE_COMMAND_LENGTH, MAX_TYPE_NAME_LENGTH };

export interface CustomAgentType {
  id: string;
  name: string;
  command: string;
  createdAt: string;
  updatedAt: string;
}

/**
 * Pre-flight validation mirroring the server's Pydantic limits, so the common
 * mistakes are caught before a round trip. Messages match both mobile clients.
 *
 * The server counts **code points**, so this must too — `String.length` counts
 * UTF-16 units and would reject a name of emoji the server would accept.
 */
export function validateCustomAgentType(name: string, command: string): string | null {
  const trimmedName = name.trim();
  const trimmedCommand = command.trim();
  if (trimmedName === '') return 'Name is required';
  if (codePointLength(trimmedName) > MAX_TYPE_NAME_LENGTH) {
    return `Name must be at most ${String(MAX_TYPE_NAME_LENGTH)} characters`;
  }
  if (trimmedCommand === '') return 'Command is required';
  if (codePointLength(trimmedCommand) > MAX_TYPE_COMMAND_LENGTH) {
    return `Command must be at most ${String(MAX_TYPE_COMMAND_LENGTH)} characters`;
  }
  return null;
}

export async function listCustomAgentTypes(): Promise<CustomAgentType[]> {
  const { data, error, response } = await relayClient.GET('/api/custom-agent-types');
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return data.map((type) => ({
    id: type.id,
    name: type.name,
    command: type.command,
    createdAt: type.created_at,
    updatedAt: type.updated_at,
  }));
}

export async function createCustomAgentType(input: {
  name: string;
  command: string;
}): Promise<CustomAgentType> {
  const body = createCustomAgentTypeRequestSchema.parse(input);
  const { data, error, response } = await relayClient.POST('/api/custom-agent-types', {
    body,
  });
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return {
    id: data.id,
    name: data.name,
    command: data.command,
    createdAt: data.created_at,
    updatedAt: data.updated_at,
  };
}

/**
 * Delete a type. Deleting also soft-deletes its saved shortcuts server-side, in
 * the same transaction and with no companion `shortcut.deleted` events.
 *
 * A **403** here means the row is already gone or was never ours — the server
 * maps not-found to 403 rather than 404 so a probe cannot enumerate other
 * accounts' ids. Both mobile clients treat it as success, since the user's
 * intent ("make this go away") is satisfied either way.
 */
export async function deleteCustomAgentType(typeId: string): Promise<void> {
  const { error, response } = await relayClient.DELETE('/api/custom-agent-types/{type_id}', {
    params: { path: { type_id: typeId } },
  });
  if (error !== undefined && response.status !== 403) {
    throw toApiError(response, error);
  }
}

/** The computer's own list, as `GET /api/custom-agent-types` and its event carry it. */
export interface AgentCustomAgentTypes {
  types: CustomAgentType[];
  /** The one-time import from the account list was answered on this computer. */
  importDone: boolean;
}

function fromWire(type: {
  id: string;
  name: string;
  command: string;
  created_at: string;
  updated_at: string;
}): CustomAgentType {
  return {
    id: type.id,
    name: type.name,
    command: type.command,
    createdAt: type.created_at,
    updatedAt: type.updated_at,
  };
}

/** Decode the computer's list. Throws on a shape that is not the contract's. */
export function decodeAgentCustomAgentTypes(payload: unknown): AgentCustomAgentTypes {
  const decoded = agentCustomAgentTypesSchema.parse(payload);
  return { types: decoded.types.map(fromWire), importDone: decoded.import_done };
}

type ImportCustomAgentTypesBody = components['schemas']['ImportCustomAgentTypesRequest'];

/** The ID becomes a path segment: only the contract's form goes out. */
function checkedTypeId(typeId: string): string {
  if (!CUSTOM_TYPE_ID_PATTERN.test(typeId)) throw new RangeError('custom agent type ID has a wrong form');
  return typeId;
}

// The answers of the computer's routes go through their Zod schemas too: the
// `custom_agent_types.changed` event writes the same cache entry.
export async function listAgentCustomAgentTypes(agentId: string): Promise<AgentCustomAgentTypes> {
  const { data, error, response } = await createAgentClient(agentId).GET('/api/custom-agent-types');
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return decodeAgentCustomAgentTypes(data);
}

export async function createAgentCustomAgentType(
  agentId: string,
  input: { name: string; command: string },
): Promise<CustomAgentType> {
  const body = createCustomAgentTypeRequestSchema.parse(input);
  const { data, error, response } = await createAgentClient(agentId).POST(
    '/api/custom-agent-types',
    { body },
  );
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  return fromWire(customAgentTypeSchema.parse(data));
}

/**
 * Delete a type on one computer. A `404` means it is gone already, which is
 * what the user asked for. The saved shortcuts of the kind stay: another
 * computer can have a type with the same ID.
 */
export async function deleteAgentCustomAgentType(agentId: string, typeId: string): Promise<void> {
  const { error, response } = await createAgentClient(agentId).DELETE(
    '/api/custom-agent-types/{type_id}',
    { params: { path: { type_id: checkedTypeId(typeId) } } },
  );
  if (error !== undefined && response.status !== 404) {
    throw toApiError(response, error);
  }
}

export interface CustomAgentTypeImportResult extends AgentCustomAgentTypes {
  imported: string[];
  skipped: { id: string; reason: string }[];
}

/**
 * The one-time import of account types into one computer. An empty list is the
 * user's skip: the computer then sets `import_done` too.
 */
export async function importCustomAgentTypes(
  agentId: string,
  types: readonly Pick<CustomAgentType, 'id' | 'name' | 'command'>[],
): Promise<CustomAgentTypeImportResult> {
  const body: ImportCustomAgentTypesBody = customAgentTypeImportRequestSchema.parse({
    types: types.map(({ id, name, command }) => ({ id, name, command })),
  });
  const { data, error, response } = await createAgentClient(agentId).POST(
    '/api/custom-agent-types/import',
    { body },
  );
  if (error !== undefined || data === undefined) {
    throw toApiError(response, error);
  }
  const decoded = customAgentTypeImportResponseSchema.parse(data);
  return {
    types: decoded.types.map(fromWire),
    importDone: decoded.import_done,
    imported: decoded.imported,
    skipped: decoded.skipped.map(({ id, reason }) => ({ id, reason })),
  };
}
