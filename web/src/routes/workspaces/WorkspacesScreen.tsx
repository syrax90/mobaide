import { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { listAgents } from '../../api/agentRepository';
import { ErrorState } from '../../components/ErrorState';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { useSelectedAgentStore } from '../../stores/selectedAgentStore';
import { AgentSecurityNotice } from '../agents/AgentEncryption';
import { AgentPicker } from '../sessions/AgentPicker';
import { resolveSelectedAgent } from '../sessions/selectAgent';
import { WorkspaceList } from './WorkspaceList';

/**
 * Workspaces are agent-scoped, so this screen wears the same agent picker as the
 * sessions list and shares its selection (`mobaide-agent`) — switching agents in
 * one place should not silently disagree with the other.
 */
export function WorkspacesScreen() {
  const storedAgentId = useSelectedAgentStore((state) => state.selectedAgentId);
  const setSelectedAgent = useSelectedAgentStore((state) => state.setSelectedAgent);

  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
  });

  const resolved = resolveSelectedAgent(agents.data ?? [], storedAgentId);

  useEffect(() => {
    if (resolved !== null && resolved !== storedAgentId) setSelectedAgent(resolved);
  }, [resolved, storedAgentId, setSelectedAgent]);

  const selected = agents.data?.find((agent) => agent.agentId === resolved);

  return (
    <section className="page">
      <header className="page-header">
        <h1>Workspaces</h1>
        {agents.data !== undefined && resolved !== null && (
          <AgentPicker
            agents={agents.data}
            selectedAgentId={resolved}
            onSelect={setSelectedAgent}
          />
        )}
      </header>

      {agents.isPending ? (
        <p className="page-note state-loading">Loading agents…</p>
      ) : agents.isError ? (
        <ErrorState
          message="Failed to load agents."
          onRetry={() => void agents.refetch()}
        />
      ) : resolved === null ? (
        <p className="empty-state">
          No agents yet. <Link to="/agents">Set up an agent</Link> to manage its
          workspaces here.
        </p>
      ) : (
        <>
          {selected !== undefined && <AgentSecurityNotice agent={selected} />}
          <WorkspaceList
            // Remount on agent change so the list, its channel and any open undo
            // window all start clean.
            key={resolved}
            agentId={resolved}
            online={selected?.online ?? false}
          />
        </>
      )}
    </section>
  );
}
