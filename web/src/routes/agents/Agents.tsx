import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';
import { deleteAgent, listAgents, type Agent } from '../../api/agentRepository';
import { clearAgentToken } from '../../auth/agentTokens';
import { CopyableCode } from '../../components/CopyableCode';
import { ErrorState } from '../../components/ErrorState';
import { Modal } from '../../components/Modal';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { disconnectAgentEvents } from '../../realtime';
import { useLastSessionStore } from '../../stores/lastSessionStore';
import { clearRecentPaths } from '../../stores/recentPaths';
import { useSelectedAgentStore } from '../../stores/selectedAgentStore';
import { useToastStore } from '../../stores/toastStore';
import { AgentCard } from './AgentCard';
import { AgentDevicesDialog } from './AgentDevicesDialog';
import { useApprovalDialog } from './AgentEncryption';
import { AgentSettingsDialog } from './AgentSettingsDialog';
import { AgentsEmptyState } from './AgentsEmptyState';
import { RE_PAIR_COMMAND, UNINSTALL_COMMAND } from './setupCopy';
import { VoiceSettingsDialog } from './VoiceSettingsDialog';
import { useVoicePrefsStore } from '../../voice/voicePrefsStore';
import { PAIR_PATH } from '../pair/pairPaths';

type Panel =
  | { kind: 'none' }
  | { kind: 'pairAgain'; agent: Agent }
  | { kind: 'confirmDelete'; agent: Agent }
  | { kind: 'voice'; agent: Agent }
  | { kind: 'settings'; agent: Agent }
  | { kind: 'devices'; agent: Agent };

/**
 * Everything an account can do to its agents, minus pairing itself (`/pair`).
 * One panel is open at a time, as a union rather than a bag of booleans.
 */
export function Agents() {
  const queryClient = useQueryClient();
  const [panel, setPanel] = useState<Panel>({ kind: 'none' });
  const removeCancelRef = useRef<HTMLButtonElement>(null);
  const approval = useApprovalDialog();

  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
  });

  const invalidateAgents = async () => {
    await queryClient.invalidateQueries({ queryKey: queryKeys.agents() });
  };

  const remove = useMutation({
    mutationFn: (agent: Agent) => deleteAgent(agent.agentId),
    onSuccess: async (_result, agent) => {
      setPanel({ kind: 'none' });
      // `clearAgentToken`, never `sessionStore.agentDisconnect()` — that one
      // drops *every* agent's tokens, which would sign the browser out of the
      // agents it still owns.
      clearAgentToken(agent.agentId);
      disconnectAgentEvents(agent.agentId);
      useLastSessionStore.getState().clearLastUsedSession(agent.agentId);
      // Otherwise the bucket outlives the machine it names, and re-pairing an
      // agent that happens to reuse the id resurrects directories from it.
      clearRecentPaths(agent.agentId);
      useVoicePrefsStore.getState().forgetAgent(agent.agentId);
      const selected = useSelectedAgentStore.getState();
      if (selected.selectedAgentId === agent.agentId) {
        selected.setSelectedAgent(null);
      }
      await invalidateAgents();
    },
    onError: () => {
      setPanel({ kind: 'none' });
      useToastStore.getState().show('Could not remove the agent', 'error');
    },
  });

  const busy = remove.isPending;
  const isEmpty = agents.data?.length === 0;

  return (
    <section className="page">
      <header className="page-header">
        <h1>Agents</h1>
        <Link to="/">Back to sessions</Link>
      </header>

      {!isEmpty && (
        <p className="page-note">
          An agent is the Mobaide process running on a machine you want to work on.
          Pair one to run sessions on it from this browser.
        </p>
      )}

      {agents.isPending && <p className="page-note state-loading">Loading agents…</p>}
      {agents.isError && (
        <ErrorState
          message="Failed to load agents."
          onRetry={() => void agents.refetch()}
        />
      )}

      {isEmpty && <AgentsEmptyState />}

      <ul className="device-list">
        {agents.data?.map((agent) => (
          <AgentCard
            key={agent.agentId}
            agent={agent}
            busy={busy}
            onPairAgain={(target) => {
              setPanel({ kind: 'pairAgain', agent: target });
            }}
            onDelete={(target) => {
              setPanel({ kind: 'confirmDelete', agent: target });
            }}
            onVoice={(target) => {
              setPanel({ kind: 'voice', agent: target });
            }}
            onSettings={(target) => {
              setPanel({ kind: 'settings', agent: target });
            }}
            onDevices={(target) => {
              setPanel({ kind: 'devices', agent: target });
            }}
            onApproveFromOtherDevice={approval.open}
          />
        ))}
      </ul>

      {/* The guide of the empty state already is "Add an agent". */}
      {!isEmpty && (
        <div className="button-row">
          <Link className="button button-primary" to={PAIR_PATH}>
            Add an agent
          </Link>
        </div>
      )}

      {approval.dialog}

      {panel.kind === 'voice' && (
        <VoiceSettingsDialog
          // The live row, not the one the dialog opened with: the dialog
          // acts on the agent coming back online.
          agent={agents.data?.find((row) => row.agentId === panel.agent.agentId) ?? panel.agent}
          onClose={() => {
            setPanel({ kind: 'none' });
          }}
        />
      )}

      {panel.kind === 'settings' && (
        <AgentSettingsDialog
          agent={agents.data?.find((row) => row.agentId === panel.agent.agentId) ?? panel.agent}
          onClose={() => {
            setPanel({ kind: 'none' });
          }}
        />
      )}

      {panel.kind === 'devices' && (
        <AgentDevicesDialog
          agent={agents.data?.find((row) => row.agentId === panel.agent.agentId) ?? panel.agent}
          onClose={() => {
            setPanel({ kind: 'none' });
          }}
        />
      )}

      {panel.kind === 'pairAgain' && (
        <Modal
          labelledBy="pair-again-title"
          onClose={() => {
            setPanel({ kind: 'none' });
          }}
        >
          <h2 id="pair-again-title">Pair again at the computer</h2>
          <p>
            Do this when &ldquo;{panel.agent.name}&rdquo; can no longer connect to your account.
            On that computer, run:
          </p>
          <CopyableCode label="Pair again" value={RE_PAIR_COMMAND} />
          <p>Then paste the code line that it prints, or open its link.</p>
          <div className="button-row">
            <Link className="button button-primary" to={PAIR_PATH}>
              Enter the code
            </Link>
            <button
              type="button"
              className="button"
              onClick={() => {
                setPanel({ kind: 'none' });
              }}
            >
              Close
            </button>
          </div>
        </Modal>
      )}

      {panel.kind === 'confirmDelete' && (
        <Modal
          role="alertdialog"
          labelledBy="remove-agent-title"
          dismissible={!remove.isPending}
          initialFocus={removeCancelRef}
          onClose={() => {
            setPanel({ kind: 'none' });
          }}
        >
          <h2 id="remove-agent-title">Remove agent?</h2>
          <p>
            Removes &ldquo;{panel.agent.name}&rdquo; and all of its data from your account.
            Mobaide stays installed on the computer.
          </p>
          <p>To uninstall it too, run this on the computer:</p>
          <CopyableCode label="Uninstall Mobaide" value={UNINSTALL_COMMAND} />
          <div className="button-row">
            <button
              type="button"
              className="button button-danger"
              disabled={remove.isPending}
              onClick={() => {
                remove.mutate(panel.agent);
              }}
            >
              Remove
            </button>
            <button
              type="button"
              ref={removeCancelRef}
              className="button"
              disabled={remove.isPending}
              onClick={() => {
                setPanel({ kind: 'none' });
              }}
            >
              Cancel
            </button>
          </div>
        </Modal>
      )}
    </section>
  );
}
