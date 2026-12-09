/**
 * `custom_agent_types.changed`, applied straight to the query cache.
 *
 * The payload is the whole answer of the agent's `GET /api/custom-agent-types`
 * (PROTOCOL.md "Custom agent types on the agent"), sent after each change and in
 * the snapshot of each new events connection. A snapshot, so it is written, not
 * invalidated.
 */
import type { QueryClient } from '@tanstack/react-query';
import {
  decodeAgentCustomAgentTypes,
  type AgentCustomAgentTypes,
} from '../api/customAgentTypeRepository';
import { queryKeys } from '../lib/queryKeys';

export function applyAgentCustomTypesSnapshot(
  client: QueryClient,
  agentId: string,
  payload: unknown,
): 'applied' | 'dropped' {
  let decoded: AgentCustomAgentTypes;
  try {
    decoded = decodeAgentCustomAgentTypes(payload);
  } catch {
    return 'dropped';
  }
  const key = queryKeys.agentCustomAgentTypes(agentId);
  // A GET started before this frame could resolve after it with an older list.
  void client.cancelQueries({ queryKey: key });
  client.setQueryData<AgentCustomAgentTypes>(key, decoded);
  return 'applied';
}
