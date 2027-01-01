import { useQuery } from '@tanstack/react-query';
import { Suspense, lazy, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router';
import { listAgents } from '../../api/agentRepository';
import { queryKeys, wsBackedQueryOptions } from '../../lib/queryKeys';
import { closeAttentionNotification } from '../../notifications/notificationService';
import { isChatSession } from '../../protocol/dto/session';
import { isValidAgentId, isValidSessionId } from '../../protocol/ids';
import {
  forceReconnectAgentEvents,
  useAgentEvents,
  useConnectionStore,
  useSessionsSynced,
} from '../../realtime';
import { agentEventsChannelName } from '../../realtime/channels';
import { useVisibleSessionStore } from '../../stores/visibleSessionStore';
import { AgentBlockNotice, useAgentBlock, useApprovalDialog } from '../agents/AgentEncryption';
import { claimAutoResumeAttempt } from '../sessions/autoResume';
import { OnlineAgentChannels } from '../terminal/OnlineAgentChannels';
import { useSessionRow } from '../terminal/useSessionRow';

// Both lazy: xterm and its WebGL addon must not ride along for a chat session.
const TerminalScreen = lazy(async () => {
  const module = await import('../terminal/TerminalScreen');
  return { default: module.TerminalScreen };
});
const ChatScreen = lazy(async () => {
  const module = await import('./ChatScreen');
  return { default: module.ChatScreen };
});

type SessionUi = 'chat' | 'terminal';

/**
 * `/agents/:agentId/sessions/:sessionId` — picks the chat or the terminal
 * screen from the session row's `ui`, before either attaches a socket.
 *
 * The decision is latched per route: a session that ends while open leaves the
 * list, and must stay on the screen it was opened in.
 */
export function SessionRoute() {
  const { agentId, sessionId } = useParams();
  // Outside the block notice: an approval pins the computer and the notice goes.
  const approval = useApprovalDialog();
  // A link or a notification gives these IDs. One that is not valid opens nothing.
  if (
    agentId === undefined ||
    sessionId === undefined ||
    !isValidAgentId(agentId) ||
    !isValidSessionId(sessionId)
  ) {
    return (
      <section className="page">
        <h1>Session not specified</h1>
        <Link to="/">Back to sessions</Link>
      </section>
    );
  }
  return (
    <>
      <OnlineAgentChannels />
      <SessionUiSwitch
        agentId={agentId}
        sessionId={sessionId}
        onApproveFromOtherDevice={approval.open}
      />
      {approval.dialog}
    </>
  );
}

function SessionUiSwitch({
  agentId,
  sessionId,
  onApproveFromOtherDevice,
}: {
  agentId: string;
  sessionId: string;
  onApproveFromOtherDevice: () => void;
}) {
  useAgentEvents(agentId);
  const synced = useSessionsSynced(agentId);
  const row = useSessionRow(agentId, sessionId);
  const status = useConnectionStore(
    (state) => state.channels[agentEventsChannelName(agentId)]?.status,
  );
  const connected = status === 'connected';
  const block = useAgentBlock(agentId);
  // Asked only once the channel gave up: a computer that left the account
  // cannot be reconnected to.
  const agents = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: listAgents,
    ...wsBackedQueryOptions,
    enabled: status === 'stopped',
  });
  const notInAccount =
    agents.data !== undefined && !agents.data.some((agent) => agent.agentId === agentId);
  // Reconnect is offered once the list says the computer is still there, or
  // the list could not be had: before that the button might vanish at once.
  const listAnswered = agents.data !== undefined || agents.failureCount > 0;
  const route = `${agentId}/${sessionId}`;
  const [latched, setLatched] = useState<{ route: string; ui: SessionUi } | null>(null);

  // The suppression input both mobile clients call a `ForegroundSessionTracker`:
  // an attention alert for the session already on screen is noise. Set here,
  // not in the lazy screens, so an alert that beats their chunk (a new session
  // asking to trust its folder) is suppressed too. Session id, not the channel
  // key — that is what the event carries.
  useEffect(() => {
    const { setVisibleSession, clearVisibleSession } = useVisibleSessionStore.getState();
    setVisibleSession(sessionId);
    closeAttentionNotification(sessionId);
    return () => {
      clearVisibleSession(sessionId);
    };
  }, [sessionId]);

  // The user is already in a session of this computer: its one auto-resume
  // would bounce them from the list back into a session.
  useEffect(() => {
    claimAutoResumeAttempt(agentId);
  }, [agentId]);

  let ui: SessionUi | null = latched?.route === route ? latched.ui : null;
  if (ui === null && row !== undefined) ui = isChatSession(row) ? 'chat' : 'terminal';
  // Synced and still absent: the terminal screen owns "That session has ended."
  if (ui === null && synced) ui = 'terminal';

  useEffect(() => {
    if (ui !== null && (latched?.route !== route || latched.ui !== ui)) {
      setLatched({ route, ui });
    }
  }, [ui, route, latched]);

  const placeholder = (
    <section className="terminal-page terminal-page-empty">
      <p className="state-loading" role="status">
        {connected ? 'Opening the session' : 'Connecting to your computer'}
      </p>
    </section>
  );
  if (ui === null) {
    // A computer that the secure channel blocks never connects: say why,
    // instead of "connecting" forever.
    if (block !== null) {
      return (
        <section className="terminal-page terminal-page-empty">
          <AgentBlockNotice block={block} onApproveFromOtherDevice={onApproveFromOtherDevice} />
        </section>
      );
    }
    // A channel that gave up does not try again by itself.
    if (status === 'stopped') {
      return (
        <section className="terminal-page terminal-page-empty">
          {notInAccount ? (
            <p role="status">This computer is not in your account.</p>
          ) : (
            <>
              <p role="status">Disconnected</p>
              {listAnswered && (
                <button
                  type="button"
                  className="button"
                  onClick={() => forceReconnectAgentEvents(agentId)}
                >
                  Reconnect
                </button>
              )}
            </>
          )}
          <Link to="/">Back to sessions</Link>
        </section>
      );
    }
    return placeholder;
  }
  return (
    <Suspense fallback={placeholder}>{ui === 'chat' ? <ChatScreen /> : <TerminalScreen />}</Suspense>
  );
}
