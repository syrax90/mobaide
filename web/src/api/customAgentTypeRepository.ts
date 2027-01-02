/**
 * The custom agent types of one computer (PROTOCOL.md "Custom agent types on
 * the agent"). A type is launched by sending `cli: "custom_<id>"` and nothing
 * else: the agent finds the command itself.
 */
import { createAgentClient } from './clients';
import { toApiError } from './errors';
import {
  agentCustomAgentTypesSchema,
  codePointLength,
  createCustomAgentTypeRequestSchema,
  CUSTOM_TYPE_ID_PATTERN,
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

/** The computer's own list, as `GET /api/custom-agent-types` and its event carry it. */
export interface AgentCustomAgentTypes {
  types: CustomAgentType[];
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
  return { types: decoded.types.map(fromWire) };
}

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
