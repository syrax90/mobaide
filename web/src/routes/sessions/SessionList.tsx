import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { listCustomAgentTypes } from '../../api/customAgentTypeRepository';
import { listSessions } from '../../api/sessionRepository';
import { listWorkspaces } from '../../api/workspaceRepository';
import { ErrorState } from '../../components/ErrorState';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import type { SessionResponse } from '../../protocol/dto/session';
import {
  forceReconnectAgentEvents,
  useAgentEvents,
  useSessionsSynced,
} from '../../realtime';
import { useLastSessionStore } from '../../stores/lastSessionStore';
import { useSessionsPanelStore } from '../../stores/sessionsPanelStore';
import { useAgentBlock } from '../agents/AgentEncryption';
import { AutoScanSection } from '../autoscan/AutoScanSection';
import {
  IDLE_GROUP_KEY,
  groupSessionsByWorkspace,
  reorderableWorkspaces,
  splitIdleWorkspaces,
} from '../terminal/sessionsTree';
import { TreeToggle } from '../terminal/TreeToggle';
import { REORDER_HINT } from './create/DragHandle';
import { ReorderIcon } from './ReorderIcon';
import { SessionCard } from './SessionCard';
import { SortableSection } from './SortableSection';
import { StopSessionDialog } from './StopSessionDialog';
import {
  customTypeNameMap,
  sessionDialogLabel,
  sessionKindLabel,
  worktreeInUse,
} from './sessionDisplay';
import { newSessionPath } from './terminalPath';
import { useAutoResume } from './useAutoResume';
import { useStopSession } from './useStopSession';
import { useOrderedWorkspaces, useSaveWorkspaceOrder } from './useTreeOrderSaves';
import { moveAnnouncement } from '../workspaces/reorder';

interface SessionListProps {
  agentId: string;
  online: boolean;
}

export function SessionList({ agentId, online }: SessionListProps) {
  const [stopTarget, setStopTarget] = useState<SessionResponse | null>(null);
  const setLastUsedSession = useLastSessionStore((state) => state.setLastUsedSession);

  // Held open even while the agent is offline: close code 4012 is the ordinary
  // attach-to-an-offline-agent case and reconnects, so the agent coming back
  // pushes its snapshot with no extra work here.
  useAgentEvents(agentId);
  const synced = useSessionsSynced(agentId);
  // While encryption blocks the computer, every call answers 503. The block
  // above the list says why and carries the action.
  const block = useAgentBlock(agentId);

  const sessions = useQuery({
    queryKey: queryKeys.sessions(agentId),
    queryFn: () => listSessions(agentId),
    // Disabled while offline: the relay answers 503 for an offline agent, which
    // the global query-error toast would fire on every mount.
    enabled: online,
    ...wsBackedQueryOptions,
  });

  const customTypes = useQuery({
    queryKey: queryKeys.customAgentTypes(),
    queryFn: listCustomAgentTypes,
    ...wsBackedQueryOptions,
  });

  // Every connect pushes a `projects.changed` snapshot into this cache, as
  // for the sessions panel. Offline, the same 503 rule as the sessions query.
  const workspaces = useQuery({
    queryKey: queryKeys.workspaces(agentId),
    queryFn: () => listWorkspaces(agentId),
    enabled: online,
    ...wsBackedQueryOptions,
  });
  const orderedWorkspaces = useOrderedWorkspaces(agentId, workspaces.data);
  // The panel's tree for this one agent, with the same folds.
  const { active, idle } = splitIdleWorkspaces(
    groupSessionsByWorkspace(sessions.data ?? [], orderedWorkspaces),
  );
  const reorderTargets = reorderableWorkspaces(active);
  const collapsed = useSessionsPanelStore((state) => state.collapsed);
  const toggleCollapsed = useSessionsPanelStore((state) => state.toggleCollapsed);
  const idleKey = `${agentId}/${IDLE_GROUP_KEY}`;
  const idleOpen = collapsed.includes(idleKey);
  const [reordering, setReordering] = useState(false);
  const showReorder = reordering && reorderTargets.length > 1;
  const saveWorkspaceOrder = useSaveWorkspaceOrder();
  const [announcement, setAnnouncement] = useState('');

  // Passing `undefined` while offline leaves the module-level attempt
  // unclaimed, so auto-resume still fires once the agent returns. A disabled
  // query still serves cached rows, and a snapshot may have seeded them from
  // the wizard's channel, so without this the list could redirect into a
  // terminal on an unreachable agent and never show the offline state.
  useAutoResume(agentId, online ? sessions.data : undefined, synced);

  const stop = useStopSession(agentId, {
    onSettled: () => {
      setStopTarget(null);
    },
  });

  const names = customTypeNameMap(customTypes.data);

  return (
    <>
      {/* Above the sessions, where iOS mounts its `AutoScanCard`. It rides the
          agent-events channel this component already opened, so it costs one
          REST seed and nothing else. */}
      <AutoScanSection agentId={agentId} online={online} />

      <div className="sessions-toolbar">
        <Link className="button button-primary" to={newSessionPath(agentId)}>
          New session
        </Link>
        <button
          type="button"
          className="button"
          onClick={() => {
            forceReconnectAgentEvents(agentId);
            // `refetch()` ignores `enabled`, so refetching while offline would
            // fire exactly the 503 (twice, then a toast) that the gate exists to
            // prevent. Reconnecting the socket is the whole of Refresh here —
            // the agent pushes a snapshot as soon as it is back.
            if (online) void sessions.refetch();
          }}
        >
          Refresh
        </button>
        {online && reorderTargets.length > 1 && (
          <button
            type="button"
            className={showReorder ? 'button' : 'button button-icon'}
            aria-pressed={showReorder}
            aria-label={showReorder ? undefined : 'Reorder'}
            title={showReorder ? undefined : 'Reorder workspaces'}
            onClick={() => {
              setReordering(!showReorder);
            }}
          >
            {showReorder ? 'Done' : <ReorderIcon />}
          </button>
        )}
      </div>

      {/* Offline is checked before `isPending`: a disabled query with a cold
          cache reports pending forever, which would render a permanent spinner. */}
      {!online ? (
        <p className="empty-state">This agent is offline.</p>
      ) : sessions.isPending ? (
        <p className="page-note state-loading">Loading sessions…</p>
      ) : sessions.isError ? (
        block !== null ? null : (
          <ErrorState
            message="Failed to load sessions."
            onRetry={() => void sessions.refetch()}
          />
        )
      ) : showReorder ? (
        <div className="session-reorder">
          <p className="field-hint">{REORDER_HINT}</p>
          <SortableSection
            title="Workspaces"
            entries={reorderTargets.map((name) => ({ key: name, label: name }))}
            onReorder={(keys, moved, to) => {
              saveWorkspaceOrder(agentId, keys);
              setAnnouncement(moveAnnouncement(moved.label, to, keys.length));
            }}
          />
          <p className="visually-hidden" role="status" aria-live="polite">
            {announcement}
          </p>
        </div>
      ) : (
        <div className="session-tree">
          {active.length === 0 && <p className="empty-state">No active sessions</p>}
          {active.map((group) => {
            const label = group.workspace ?? 'Other folders';
            const foldKey = `${agentId}/${group.key}`;
            const expanded = !collapsed.includes(foldKey);
            return (
              <section key={group.key} className="session-group" aria-label={label}>
                <div className="sessions-tree-head">
                  <TreeToggle
                    label={label}
                    count={group.sessions.length}
                    expanded={expanded}
                    onToggle={() => {
                      toggleCollapsed(foldKey);
                    }}
                  />
                  {group.configured && group.workspace !== null && (
                    <Link
                      className="button button-icon sessions-tree-add"
                      to={newSessionPath(agentId, group.workspace)}
                      aria-label={`New session in ${label}`}
                      title={`New session in ${label}`}
                    >
                      +
                    </Link>
                  )}
                </div>
                {expanded && (
                  <ul className="device-list session-list">
                    {group.sessions.map((session) => (
                      <SessionCard
                        key={session.session_id}
                        agentId={agentId}
                        session={session}
                        kindLabel={sessionKindLabel(session, names)}
                        onOpen={(sessionId) => {
                          // Web writes this on open as well as on create —
                          // attaching to a session started elsewhere is the
                          // browser's main job, so a create-only write would
                          // leave auto-resume dormant.
                          setLastUsedSession(agentId, sessionId);
                        }}
                        onStop={setStopTarget}
                      />
                    ))}
                  </ul>
                )}
              </section>
            );
          })}
          {idle.length > 0 && (
            <section className="session-group" aria-label="Other workspaces">
              <div className="sessions-tree-head">
                <TreeToggle
                  label="Other workspaces"
                  count={idle.length}
                  expanded={idleOpen}
                  onToggle={() => {
                    toggleCollapsed(idleKey);
                  }}
                />
              </div>
              {idleOpen && (
                <ul className="sessions-tree-groups" aria-label="Other workspaces">
                  {idle.map((group) => {
                    const label = group.workspace ?? '';
                    return (
                      <li key={group.key} className="sessions-tree-group">
                        <div className="sessions-tree-head">
                          <span className="sessions-tree-toggle sessions-tree-empty">
                            <span className="sessions-tree-name">{label}</span>
                          </span>
                          <Link
                            className="button button-icon sessions-tree-add"
                            to={newSessionPath(agentId, label)}
                            aria-label={`New session in ${label}`}
                            title={`New session in ${label}`}
                          >
                            +
                          </Link>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}
        </div>
      )}

      {stopTarget !== null && (
        <StopSessionDialog
          label={sessionDialogLabel(stopTarget, names)}
          worktreeBranch={stopTarget.worktree_branch}
          worktreeInUse={worktreeInUse(stopTarget, sessions.data)}
          busy={stop.isPending}
          onStop={(force, removeWorktree) => {
            stop.mutate({ sessionId: stopTarget.session_id, force, removeWorktree });
          }}
          onCancel={() => {
            setStopTarget(null);
          }}
        />
      )}
    </>
  );
}
