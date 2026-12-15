import {
  type ReactNode,
  type Ref,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router';
import { type Agent, listAgents } from '../../api/agentRepository';
import { listSessions } from '../../api/sessionRepository';
import { listWorkspaces, type WorkspaceInfo } from '../../api/workspaceRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import type { SessionResponse } from '../../protocol/dto/session';
import { useSessionsSynced } from '../../realtime';
import { useLastSessionStore } from '../../stores/lastSessionStore';
import { useSelectedAgentStore } from '../../stores/selectedAgentStore';
import { useSessionsPanelStore } from '../../stores/sessionsPanelStore';
import { type DepartingSession, useStopHandOffStore } from '../../stores/stopHandOffStore';
import { useToastStore } from '../../stores/toastStore';
import { useAgentBlock } from '../agents/AgentEncryption';
import { SessionStatusChip, SessionStatusIndicator } from '../sessions/SessionStatus';
import { type SortableEntry, SortableSection } from '../sessions/SortableSection';
import { REORDER_HINT } from '../sessions/create/DragHandle';
import { ReorderIcon } from '../sessions/ReorderIcon';
import { StopSessionDialog } from '../sessions/StopSessionDialog';
import { claimAutoResumeAttempt } from '../sessions/autoResume';
import {
  canStopSession,
  customTypeNameMap,
  nearestOpenSession,
  sessionDialogLabel,
  sessionKindLabel,
  sessionTitle,
  worktreeInUse,
} from '../sessions/sessionDisplay';
import { newSessionPath, terminalPath } from '../sessions/terminalPath';
import { useStopSession } from '../sessions/useStopSession';
import { useCustomAgentTypes } from '../sessions/useCustomAgentTypes';
import {
  useOrderedAgents,
  useOrderedWorkspaces,
  useSaveAgentOrder,
  useSaveWorkspaceOrder,
  useWorkspaceOrderOverrides,
  withWorkspaceOverride,
} from '../sessions/useTreeOrderSaves';
import { moveAnnouncement } from '../workspaces/reorder';
import {
  IDLE_GROUP_KEY,
  displayOrder,
  folderName,
  groupSessionsByWorkspace,
  reorderableWorkspaces,
  splitIdleWorkspaces,
} from './sessionsTree';
import { TreeToggle } from './TreeToggle';

/** Past the 240 ms `sessions-panel-item-leave` fold-out in global.css. */
const LEAVE_MS = 300;

/**
 * Where the panel's list was last scrolled, for this tab. Each session screen
 * mounts a panel of its own, so without it a switch made in the pinned rail
 * would open the next screen's rail at the top of the list.
 */
let listScrollTop = 0;

interface SessionsPanelProps {
  agentId: string;
  sessionId: string;
  /** Docked beside the grid (no scrim, no light-dismiss) or an overlay. */
  docked: boolean;
  pinned: boolean;
  onPinnedChange: (pinned: boolean) => void;
  onClose: () => void;
  /**
   * Set when this panel opens on the session that replaced a stopped one: the
   * stopped row, which fades out of the list, and a settling frame on the
   * current row.
   */
  handOff?: { departing: DepartingSession | null } | null;
  /**
   * Attach the session about to replace a stopped one ahead of the route, so
   * its screen renders on the first frame instead of a placeholder that would
   * unmount this panel. Owned by the screen, which knows its own store.
   */
  onPrepareSession?: (session: SessionResponse) => void;
}

/**
 * The terminal's left panel (Herdr's sidebar): a tree of the account's agents,
 * each online one with its sessions grouped by workspace, for one-click
 * switching or stopping, and a way to start a session on any agent or in any
 * workspace. The workspaces with no session fold away under "Other
 * workspaces"; a reorder view sets the order of the agents and of the
 * workspaces in use. Both mobile clients render the same tree as a swipe-in
 * drawer.
 *
 * The session route keeps every online agent's events channel open
 * (`OnlineAgentChannels`), so each agent's lists here are the live caches
 * its pushes write.
 */
export function SessionsPanel({
  agentId,
  sessionId,
  docked,
  pinned,
  onPinnedChange,
  onClose,
  handOff = null,
  onPrepareSession,
}: SessionsPanelProps) {
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
  });

  // The account's order (online first, then the user's own order), so the
  // tree does not reshuffle as the user moves between agents. The agent on
  // screen is listed even before the account's list arrives.
  const listed = useOrderedAgents(agents.data) ?? [];
  const tree: { id: string; agent: Agent | undefined }[] = listed.map((agent) => ({
    id: agent.agentId,
    agent,
  }));
  if (!listed.some((agent) => agent.agentId === agentId)) {
    tree.unshift({ id: agentId, agent: undefined });
  }

  const [reordering, setReordering] = useState(false);
  const workspaceTargets = useWorkspaceReorderTargets(
    listed.filter((agent) => agent.online).map((agent) => agent.agentId),
  );
  const canReorder =
    listed.filter((agent) => agent.online).length > 1 ||
    listed.filter((agent) => !agent.online).length > 1 ||
    [...workspaceTargets.values()].some((targets) => targets.length > 1);
  const showReorder = reordering && canReorder;

  // The list opens where the last panel left it, once per mount, before the
  // current row's reveal. After the commit, because the overlay opens its
  // popover in a layout effect that runs after this panel's own, and a closed
  // popover has no box to scroll.
  const scrollRef = useRef<HTMLDivElement>(null);
  const restored = useRef(false);
  const restoreScroll = useCallback(() => {
    if (restored.current || scrollRef.current === null) return;
    restored.current = true;
    scrollRef.current.scrollTop = listScrollTop;
  }, []);
  useLayoutEffect(() => {
    queueMicrotask(restoreScroll);
  }, [restoreScroll]);

  // The heading takes focus on open so a keyboard user lands inside the panel;
  // the docked rail is part of the page and must not steal it.
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (!docked) headingRef.current?.focus();
  }, [docked]);

  return (
    <div className="sessions-panel-body">
      <header className="sessions-panel-head">
        <h2 ref={headingRef} tabIndex={-1}>
          Sessions
        </h2>
        {showReorder ? (
          <button
            type="button"
            className="button"
            onClick={() => {
              setReordering(false);
            }}
          >
            Done
          </button>
        ) : (
          canReorder && (
            <button
              type="button"
              className="button button-icon"
              aria-label="Reorder"
              title="Reorder agents and workspaces"
              onClick={() => {
                setReordering(true);
              }}
            >
              <ReorderIcon />
            </button>
          )
        )}
        <button
          type="button"
          className="button button-icon"
          aria-pressed={pinned}
          aria-label={pinned ? 'Unpin' : 'Pin'}
          title={pinned ? 'Unpin the panel' : 'Keep the panel open beside the terminal'}
          onClick={() => {
            onPinnedChange(!pinned);
          }}
        >
          <PinIcon pinned={pinned} />
        </button>
        {!docked && (
          <button
            type="button"
            className="button button-icon"
            aria-label="Close sessions panel"
            onClick={onClose}
          >
            ✕
          </button>
        )}
      </header>

      <div
        ref={scrollRef}
        className="sessions-panel-scroll"
        onScroll={(event) => {
          listScrollTop = event.currentTarget.scrollTop;
        }}
      >
        {showReorder ? (
          <TreeReorder agents={listed} workspaceTargets={workspaceTargets} />
        ) : (
          <ul className="sessions-tree" aria-label="Agents">
            {tree.map(({ id, agent }) => (
              <AgentNode
                key={id}
                agentId={id}
                agent={agent}
                current={id === agentId}
                sessionId={sessionId}
                docked={docked}
                restoreScroll={restoreScroll}
                handOff={id === agentId ? handOff : null}
                onPrepareSession={onPrepareSession}
                onClose={onClose}
              />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

/**
 * Per online agent, the workspaces the user can drag into a new order: the
 * configured ones that hold a session, in the tree's order. Read from the
 * caches the agents' nodes fill; no fetch of its own.
 */
function useWorkspaceReorderTargets(agentIds: readonly string[]): Map<string, string[]> {
  const overrides = useWorkspaceOrderOverrides();
  const results = useQueries({
    queries: agentIds.flatMap((id) => [
      {
        queryKey: queryKeys.sessions(id),
        queryFn: () => listSessions(id),
        enabled: false,
        ...wsBackedQueryOptions,
      },
      {
        queryKey: queryKeys.workspaces(id),
        queryFn: () => listWorkspaces(id),
        enabled: false,
        ...wsBackedQueryOptions,
      },
    ]),
  });
  const targets = new Map<string, string[]>();
  agentIds.forEach((id, index) => {
    const sessions = results[index * 2]?.data as SessionResponse[] | undefined;
    const workspaces = results[index * 2 + 1]?.data as WorkspaceInfo[] | undefined;
    if (sessions === undefined || workspaces === undefined) return;
    const groups = groupSessionsByWorkspace(sessions, withWorkspaceOverride(workspaces, overrides[id]));
    targets.set(id, reorderableWorkspaces(splitIdleWorkspaces(groups).active));
  });
  return targets;
}

interface TreeReorderProps {
  agents: readonly Agent[];
  workspaceTargets: ReadonlyMap<string, string[]>;
}

/**
 * The panel's reorder view: the agents (online ones first, as the tree shows
 * them), then each online agent's workspaces that hold a session. Each list
 * only reorders inside itself; offline agents and the workspaces under "Other
 * workspaces" always follow.
 */
function TreeReorder({ agents, workspaceTargets }: TreeReorderProps) {
  const saveAgents = useSaveAgentOrder();
  const saveWorkspaces = useSaveWorkspaceOrder();
  const [announcement, setAnnouncement] = useState('');
  const online = agents.filter((agent) => agent.online);
  const offline = agents.filter((agent) => !agent.online);
  const entry = (agent: Agent): SortableEntry => ({
    key: agent.agentId,
    label: agent.name,
    online: agent.online,
  });
  const ids = (list: readonly Agent[]) => list.map((agent) => agent.agentId);
  const announce = (moved: SortableEntry, to: number, total: number) => {
    setAnnouncement(moveAnnouncement(moved.label, to, total));
  };
  return (
    <div className="sessions-reorder">
      <p className="sessions-panel-note">{REORDER_HINT}</p>
      {online.length > 1 && (
        <SortableSection
          title="Online agents"
          entries={online.map(entry)}
          onReorder={(keys, moved, to) => {
            saveAgents([...keys, ...ids(offline)]);
            announce(moved, to, keys.length);
          }}
        />
      )}
      {offline.length > 1 && (
        <SortableSection
          title="Offline agents"
          entries={offline.map(entry)}
          onReorder={(keys, moved, to) => {
            saveAgents([...ids(online), ...keys]);
            announce(moved, to, keys.length);
          }}
        />
      )}
      {online.map((agent) => {
        const names = workspaceTargets.get(agent.agentId) ?? [];
        if (names.length < 2) return null;
        return (
          <SortableSection
            key={agent.agentId}
            title={`Workspaces on ${agent.name}`}
            entries={names.map((name) => ({ key: name, label: name }))}
            onReorder={(keys, moved, to) => {
              saveWorkspaces(agent.agentId, keys);
              announce(moved, to, keys.length);
            }}
          />
        );
      })}
      <p className="visually-hidden" role="status" aria-live="polite">
        {announcement}
      </p>
    </div>
  );
}

interface AgentNodeProps {
  agentId: string;
  /** `undefined` until the account's list has the agent. */
  agent: Agent | undefined;
  /** The agent of the session on screen. */
  current: boolean;
  /** The session on screen; a row of another agent never matches it. */
  sessionId: string;
  docked: boolean;
  /** Puts the list back where the last panel left it; once per panel mount. */
  restoreScroll: () => void;
  handOff: { departing: DepartingSession | null } | null;
  onPrepareSession?: (session: SessionResponse) => void;
  onClose: () => void;
}

/**
 * One agent of the tree: its header, then its sessions under their
 * workspaces. An offline agent is a header only. The agent on screen keeps
 * its node while offline, since its list is what the screen was opened from.
 */
function AgentNode({
  agentId,
  agent,
  current,
  sessionId,
  docked,
  restoreScroll,
  handOff,
  onPrepareSession,
  onClose,
}: AgentNodeProps) {
  const navigate = useNavigate();
  const synced = useSessionsSynced(agentId);
  const online = agent?.online ?? current;
  const expandable = current || online;
  const sessions = useQuery({
    queryKey: queryKeys.sessions(agentId),
    queryFn: () => listSessions(agentId),
    enabled: synced,
    ...wsBackedQueryOptions,
  });
  // Every connect pushes a `projects.changed` snapshot into this cache. It
  // lands just after the sessions snapshot that enables the query, so a cold
  // cache may still fetch once; the push cancels that fetch and wins.
  const workspaces = useQuery({
    queryKey: queryKeys.workspaces(agentId),
    queryFn: () => listWorkspaces(agentId),
    enabled: synced,
    ...wsBackedQueryOptions,
  });
  const block = useAgentBlock(agentId);
  // Each computer names its own custom types.
  const customTypes = useCustomAgentTypes(agentId, { enabled: synced });
  const names = customTypeNameMap(customTypes.types);
  const collapsed = useSessionsPanelStore((state) => state.collapsed);
  const toggleCollapsed = useSessionsPanelStore((state) => state.toggleCollapsed);
  const setLastUsedSession = useLastSessionStore((state) => state.setLastUsedSession);
  const clearLastUsedSession = useLastSessionStore((state) => state.clearLastUsedSession);
  const setSelectedAgent = useSelectedAgentStore((state) => state.setSelectedAgent);

  // Whatever the panel opens on an agent makes it the agent the list shows,
  // so Back to the list lands on the agent the user just left. Its one
  // auto-resume is spent too: the user already went into its sessions, and
  // resuming on that list would bounce them back into the one they left.
  const adoptAgent = () => {
    setSelectedAgent(agentId);
    claimAutoResumeAttempt(agentId);
  };

  const [stopTarget, setStopTarget] = useState<SessionResponse | null>(null);
  const stopSnapshot = useRef<readonly SessionResponse[]>([]);
  // Kept on screen as a fading row even after the agent's push drops it, so a
  // stop reads as the row leaving rather than vanishing; dropped once the
  // fold-out is over, so unfolding its node later cannot replay it.
  const [departing, setDeparting] = useState<DepartingSession | null>(
    handOff?.departing ?? null,
  );
  const stop = useStopSession(agentId, {
    onSettled: () => {
      setStopTarget(null);
    },
    onStopped: (stoppedId) => {
      const index = stopSnapshot.current.findIndex((s) => s.session_id === stoppedId);
      const stoppedRow = stopSnapshot.current[index];
      const stopped = stoppedRow === undefined ? null : { session: stoppedRow, index };
      // The terminal's own gone-check never ejects a session it has seen alive,
      // so leaving the one on screen is this panel's job — and it must happen
      // before the eviction tears the live view down under the user. The
      // nearest open session of the same agent, by its place in the tree,
      // takes its place; only with none left does the list open, after
      // clearing last-used so auto-resume, which may not have been claimed
      // yet, cannot send it straight back into the cached session. Either way
      // the agent is adopted, as for any session the panel opens.
      if (current && stoppedId === sessionId) {
        adoptAgent();
        const order = displayOrder(
          groupSessionsByWorkspace(stopSnapshot.current, orderedWorkspaces),
        );
        const next = nearestOpenSession(order, sessions.data ?? [], stoppedId);
        if (next !== null) {
          useStopHandOffStore.getState().setHandOff({
            agentId,
            sessionId: next,
            departing: stopped,
            overlayOpen: !docked,
          });
          const nextRow = (sessions.data ?? []).find((s) => s.session_id === next);
          if (nextRow !== undefined) onPrepareSession?.(nextRow);
          setLastUsedSession(agentId, next);
          void navigate(terminalPath(agentId, next), { replace: true });
        } else {
          clearLastUsedSession(agentId);
          void navigate('/', { replace: true });
        }
      } else {
        setDeparting(stopped);
      }
      useToastStore.getState().show('Session stopped.', 'success');
    },
  });

  const arriving = handOff !== null;
  // Brings the session on screen into view the first time its row mounts in
  // this node: on open, where the tree may hold other agents above it, after
  // a switch, once the reveal below opened its node, and when the tree comes
  // back from the reorder view. Only once, so unfolding that node by hand later
  // keeps the pressed header where it is. The list's old position goes back
  // first, so a row it already shows does not move. Same microtask wait as
  // `restoreScroll`.
  const revealed = useRef(false);
  const revealRow = useCallback(
    (row: HTMLLIElement | null) => {
      if (row === null || revealed.current) return;
      revealed.current = true;
      queueMicrotask(() => {
        restoreScroll();
        if (row.isConnected) row.scrollIntoView({ block: 'nearest' });
      });
    },
    [restoreScroll],
  );

  const listed = sessions.data ?? [];
  const departingId = departing?.session.session_id;
  const departed =
    departingId !== undefined && !listed.some((session) => session.session_id === departingId);
  useEffect(() => {
    if (!departed) return;
    const timer = setTimeout(() => {
      setDeparting(null);
    }, LEAVE_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [departed]);
  const shown =
    departing !== null &&
    listed.length > 0 &&
    !listed.some((session) => session.session_id === departingId)
      ? [...listed.slice(0, departing.index), departing.session, ...listed.slice(departing.index)]
      : listed;
  const orderedWorkspaces = useOrderedWorkspaces(agentId, workspaces.data);
  const groups = groupSessionsByWorkspace(shown, orderedWorkspaces);
  const { active, idle } = splitIdleWorkspaces(groups);
  const idleKey = `${agentId}/${IDLE_GROUP_KEY}`;
  // Folded until the user opens it, unlike every other node.
  const idleOpen = collapsed.includes(idleKey);
  const currentGroupKey = current
    ? (groups.find((group) => group.sessions.some((s) => s.session_id === sessionId))?.key ??
      null)
    : null;

  // The session on screen is never left inside a folded node: its agent and
  // workspace open each time the panel mounts (an overlay open, a pin change,
  // a new screen), as an editor reveals the active file. A fold made while the
  // panel is up stays until then.
  useEffect(() => {
    if (currentGroupKey === null) return;
    useSessionsPanelStore.getState().expand([agentId, `${agentId}/${currentGroupKey}`]);
  }, [agentId, currentGroupKey]);

  const open = (session: SessionResponse) => {
    if (current && session.session_id === sessionId) {
      onClose();
      return;
    }
    adoptAgent();
    setLastUsedSession(agentId, session.session_id);
    // Replace, never stack: Back still returns to wherever the terminal was
    // opened from, as on both mobile clients.
    void navigate(terminalPath(agentId, session.session_id), { replace: true });
  };

  const name = agent?.name ?? 'Connected agent';
  const expanded = expandable && !collapsed.includes(agentId);

  let body: ReactNode;
  if (!synced || sessions.data === undefined) {
    body = (
      <p className="sessions-panel-note">
        {block?.message ?? (current ? 'Reconnecting…' : 'Connecting…')}
      </p>
    );
  } else if (groups.length === 0) {
    body = <p className="sessions-panel-note">No active sessions</p>;
  } else {
    body = (
      <>
        {active.length === 0 && <p className="sessions-panel-note">No active sessions</p>}
        <ul className="sessions-tree-groups" aria-label={`Workspaces on ${name}`}>
          {active.map((group) => {
            const label = group.workspace ?? 'Other folders';
            const groupKey = `${agentId}/${group.key}`;
            const count = group.sessions.filter((s) => s.session_id !== departingId).length;
            // A group that only a stopped row still names has nothing left to
            // show or start.
            if (!group.configured && count === 0) return null;
            // A workspace whose last row is fading out reads as empty at once,
            // while its list stays mounted for the fold-out.
            const groupExpanded = count === 0 || !collapsed.includes(groupKey);
            return (
              <li key={group.key} className="sessions-tree-group">
                <div className="sessions-tree-head">
                  {count > 0 ? (
                    <TreeToggle
                      label={label}
                      count={count}
                      expanded={groupExpanded}
                      onToggle={() => {
                        toggleCollapsed(groupKey);
                      }}
                    />
                  ) : (
                    <span className="sessions-tree-toggle sessions-tree-empty">
                      <span className="sessions-tree-chevron" aria-hidden="true" />
                      <span className="sessions-tree-name">{label}</span>
                    </span>
                  )}
                  {online && group.configured && group.workspace !== null && (
                    <Link
                      className="button button-icon sessions-tree-add"
                      to={newSessionPath(agentId, group.workspace)}
                      aria-label={`New session in ${label}`}
                      title={`New session in ${label}`}
                      onClick={adoptAgent}
                    >
                      +
                    </Link>
                  )}
                </div>
                {groupExpanded && group.sessions.length > 0 && (
                  <ul className="sessions-panel-list" aria-label={`Sessions in ${label}`}>
                    {group.sessions.map((session) => {
                      const selected = current && session.session_id === sessionId;
                      return (
                        <SessionRow
                          key={session.session_id}
                          ref={selected ? revealRow : undefined}
                          session={session}
                          kindLabel={sessionKindLabel(session, names)}
                          selected={selected}
                          arriving={selected && arriving}
                          stopping={
                            stop.isPending && stop.variables.sessionId === session.session_id
                          }
                          leaving={session.session_id === departingId}
                          stopDisabled={stop.isPending}
                          onOpen={open}
                          onStop={setStopTarget}
                        />
                      );
                    })}
                  </ul>
                )}
              </li>
            );
          })}
          {idle.length > 0 && (
            <li className="sessions-tree-group">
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
                <ul className="sessions-tree-groups" aria-label={`Other workspaces on ${name}`}>
                  {idle.map((group) => {
                    const label = group.workspace ?? '';
                    return (
                      <li key={group.key} className="sessions-tree-group">
                        <div className="sessions-tree-head">
                          <span className="sessions-tree-toggle sessions-tree-empty">
                            <span className="sessions-tree-name">{label}</span>
                          </span>
                          {online && (
                            <Link
                              className="button button-icon sessions-tree-add"
                              to={newSessionPath(agentId, label)}
                              aria-label={`New session in ${label}`}
                              title={`New session in ${label}`}
                              onClick={adoptAgent}
                            >
                              +
                            </Link>
                          )}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </li>
          )}
        </ul>
      </>
    );
  }

  return (
    <li className="sessions-tree-agent">
      <div className="sessions-tree-head">
        <button
          type="button"
          className="sessions-tree-toggle sessions-tree-toggle-agent"
          aria-expanded={expandable ? expanded : undefined}
          disabled={!expandable}
          onClick={() => {
            toggleCollapsed(agentId);
          }}
        >
          <span className="sessions-tree-chevron" aria-hidden="true">
            {expandable ? (expanded ? '▾' : '▸') : ''}
          </span>
          <span
            className={`agent-status${online ? ' agent-status-online' : ''}`}
            aria-hidden="true"
          />
          <span className="sessions-tree-name sessions-panel-agent-name">{name}</span>
          <span className="sessions-panel-agent-state">{online ? 'Online' : 'Offline'}</span>
        </button>
        {online && (
          <Link
            className="button button-icon sessions-tree-add"
            to={newSessionPath(agentId)}
            aria-label={`New session on ${name}`}
            title={`New session on ${name}`}
            onClick={adoptAgent}
          >
            +
          </Link>
        )}
      </div>
      {expanded && body}

      {/* Rendered inside the panel so the overlay form, a `popover="auto"`,
          stays open beneath the modal: showModal() only hides popovers that
          are not its ancestors, and clicks in the dialog are not light
          dismissals of an ancestor. */}
      {stopTarget !== null && (
        <StopSessionDialog
          label={sessionDialogLabel(stopTarget, names)}
          worktreeBranch={stopTarget.worktree_branch}
          worktreeInUse={worktreeInUse(stopTarget, sessions.data)}
          busy={stop.isPending}
          onStop={(force, removeWorktree) => {
            stopSnapshot.current = sessions.data ?? [];
            stop.mutate({ sessionId: stopTarget.session_id, force, removeWorktree });
          }}
          onCancel={() => {
            setStopTarget(null);
          }}
        />
      )}
    </li>
  );
}

interface SessionRowProps {
  ref?: Ref<HTMLLIElement>;
  session: SessionResponse;
  kindLabel: string;
  selected: boolean;
  arriving: boolean;
  stopping: boolean;
  leaving: boolean;
  stopDisabled: boolean;
  onOpen: (session: SessionResponse) => void;
  onStop: (session: SessionResponse) => void;
}

function SessionRow({
  ref,
  session,
  kindLabel,
  selected,
  arriving,
  stopping,
  leaving,
  stopDisabled,
  onOpen,
  onStop,
}: SessionRowProps) {
  const itemClass = [
    'sessions-panel-item',
    selected && 'sessions-panel-item-current',
    arriving && 'sessions-panel-item-arriving',
    stopping && 'sessions-panel-item-stopping',
    leaving && 'sessions-panel-item-leaving',
  ]
    .filter(Boolean)
    .join(' ');
  // The group names the workspace; a session started in a typed folder shows
  // that folder instead.
  const folder =
    session.project_name === undefined && session.cwd !== undefined && session.cwd !== ''
      ? folderName(session.cwd)
      : undefined;
  return (
    // The item, not the row button, carries the frame so the stop control sits
    // inside it, as on both mobile clients; a button cannot nest inside another.
    <li
      ref={ref}
      className={itemClass}
      aria-hidden={leaving ? 'true' : undefined}
      inert={leaving}
    >
      <button
        type="button"
        className="sessions-panel-row"
        aria-current={selected ? 'true' : undefined}
        onClick={() => {
          onOpen(session);
        }}
      >
        <SessionStatusIndicator session={session} />
        <span className="session-text">
          <span className="session-title">{sessionTitle(session, kindLabel)}</span>
          <span className="session-kind">{[kindLabel, folder].filter(Boolean).join(' · ')}</span>
        </span>
        <SessionStatusChip session={session} />
      </button>
      {canStopSession(session.state) && (
        <button
          type="button"
          className="button button-icon sessions-panel-stop"
          aria-label="Stop session"
          title="Stop session"
          disabled={stopDisabled}
          onClick={() => {
            onStop(session);
          }}
        >
          <StopIcon />
        </button>
      )}
    </li>
  );
}

/** A filled square, the media "stop" glyph, on the same 16-unit pixel grid. */
function StopIcon() {
  return (
    <svg
      className="sessions-panel-stop-icon"
      viewBox="0 0 16 16"
      aria-hidden="true"
      focusable="false"
    >
      <rect x="3" y="3" width="10" height="10" />
    </svg>
  );
}

/** A 2px-wide diagonal, bottom-left to top-right, on the 16-unit grid. */
const SLASH =
  'M13 2h2v1h-2zM12 3h2v1h-2zM11 4h2v1h-2zM10 5h2v1h-2zM9 6h2v1h-2zM8 7h2v1h-2z' +
  'M7 8h2v1h-2zM6 9h2v1h-2zM5 10h2v1h-2zM4 11h2v1h-2zM3 12h2v1h-2zM2 13h2v1h-2z';

/**
 * The pin toggle's glyph: a hollow pushpin while the panel is loose, a filled
 * one struck through once it is pinned, so the icon shows the action the
 * press performs, as the former "Pin"/"Unpin" labels did. Drawn on a pixel
 * grid to match the rest of the chrome; `aria-hidden` because the button's
 * `aria-label` already names the action.
 */
function PinIcon({ pinned }: { pinned: boolean }) {
  return (
    <svg
      className="sessions-panel-header-icon"
      viewBox="0 0 16 16"
      aria-hidden="true"
      focusable="false"
    >
      {pinned ? (
        <rect x="5" y="1" width="6" height="6" />
      ) : (
        <>
          <rect x="5" y="1" width="6" height="1" />
          <rect x="5" y="2" width="1" height="5" />
          <rect x="10" y="2" width="1" height="5" />
        </>
      )}
      <rect x="3" y="7" width="10" height="2" />
      <rect x="7" y="9" width="2" height="5" />
      {pinned && (
        <>
          {/* A one-pixel gap either side keeps the slash legible over the body. */}
          <path className="sessions-panel-pin-gap" transform="translate(-1 0)" d={SLASH} />
          <path className="sessions-panel-pin-gap" transform="translate(1 0)" d={SLASH} />
          <path d={SLASH} />
        </>
      )}
    </svg>
  );
}
