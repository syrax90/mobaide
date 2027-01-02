import type { Agent } from '../../api/agentRepository';
import { relayDateTime } from '../../lib/dateTime';
import { DEVICE_LIST_COPY } from '../../securechannel/encryptionCopy';
import { useSecureChannelStore } from '../../securechannel/runtime';
import { AgentEncryptionRows } from './AgentEncryption';

interface AgentCardProps {
  agent: Agent;
  busy: boolean;
  onPairAgain: (agent: Agent) => void;
  onDelete: (agent: Agent) => void;
  onVoice: (agent: Agent) => void;
  onSettings: (agent: Agent) => void;
  /** The device list of an encrypted computer. */
  onDevices?: (agent: Agent) => void;
  /** Lets this browser in at a computer that it is not enrolled with. */
  onApproveFromOtherDevice: () => void;
}

/**
 * One agent row.
 *
 * Android shows the agent id in monospace and iOS does not; web keeps it,
 * because a browser user pairing several hosts is the first person who can see
 * more than one agent at a time and the id is what each host carries. The agent
 * version is web-only for the same reason — mobile's `AgentSummaryResponse`
 * decodes it but neither client renders it, and it is the fastest way to spot
 * the host that missed an auto-update.
 */
export function AgentCard({
  agent,
  busy,
  onPairAgain,
  onDelete,
  onVoice,
  onSettings,
  onDevices,
  onApproveFromOtherDevice,
}: AgentCardProps) {
  // Only a computer that this account pinned has a device list for this
  // device. Offline too: the dialog then says so.
  const pinned = useSecureChannelStore((state) => state.pinned.has(agent.agentId));
  return (
    <li className="device-card">
      <div className="device-card-head agent-card-head">
        <span className="device-name">{agent.name}</span>
        <span className="agent-state">
          <span
            className={`agent-status${agent.online ? ' agent-status-online' : ''}`}
            aria-hidden="true"
          />
          <span className="agent-state-label">{agent.online ? 'Online' : 'Offline'}</span>
        </span>
        <div className="button-row">
          {/* Voice and the settings live on the agent's own computer, so they
              are reachable only while the agent is online. */}
          {agent.online && (
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={() => {
                onVoice(agent);
              }}
            >
              Voice input
            </button>
          )}
          {agent.online && (
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={() => {
                onSettings(agent);
              }}
            >
              Settings
            </button>
          )}
          {pinned && onDevices !== undefined && (
            <button
              type="button"
              className="button"
              disabled={busy}
              onClick={() => {
                onDevices(agent);
              }}
            >
              {DEVICE_LIST_COPY.button}
            </button>
          )}
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => {
              onPairAgain(agent);
            }}
          >
            Pair again
          </button>
          <button
            type="button"
            className="button button-danger"
            disabled={busy}
            onClick={() => {
              onDelete(agent);
            }}
          >
            Remove
          </button>
        </div>
      </div>
      <dl className="device-meta">
        <div>
          <dt>Agent id</dt>
          <dd className="device-id">{agent.agentId}</dd>
        </div>
        <div>
          <dt>Version</dt>
          <dd>{agent.agentVersion ?? '—'}</dd>
        </div>
        <div>
          <dt>Added</dt>
          <dd>{relayDateTime(agent.createdAt)}</dd>
        </div>
        <div>
          <dt>Last seen</dt>
          <dd>{agent.lastSeenAt === null ? '—' : relayDateTime(agent.lastSeenAt)}</dd>
        </div>
        <AgentEncryptionRows agent={agent} onApproveFromOtherDevice={onApproveFromOtherDevice} />
      </dl>
    </li>
  );
}
