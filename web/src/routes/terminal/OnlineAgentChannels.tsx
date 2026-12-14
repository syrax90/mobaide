import { useQuery } from '@tanstack/react-query';
import { listAgents } from '../../api/agentRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { useAgentEvents } from '../../realtime';

/**
 * Keeps the events channel of every online agent open while a session screen
 * is up. The sessions panel lists each agent's sessions from those channels'
 * pushes, and a switch to another agent's session lands on a list that is
 * already synced, so the screen opens without a reconnect in between.
 *
 * An agent that goes offline drops out of the account's list (the user
 * channel's `agent.status_changed` refreshes it), which closes its channel.
 */
export function OnlineAgentChannels() {
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
  });
  return (agents.data ?? [])
    .filter((agent) => agent.online)
    .map((agent) => <AgentChannel key={agent.agentId} agentId={agent.agentId} />);
}

function AgentChannel({ agentId }: { agentId: string }) {
  useAgentEvents(agentId);
  return null;
}
