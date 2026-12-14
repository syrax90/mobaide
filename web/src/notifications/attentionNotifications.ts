/**
 * Turns a `session.attention` event into something the user notices.
 *
 * **Edge-triggered only, deliberately.** The `attention` field on a session is
 * *latched* on the agent — cleared only by a client PTY write, a
 * `UserPromptSubmit` hook, or output resuming — so every full-state snapshot
 * (`GET /api/sessions`, `sessions.changed`, `session.updated`) keeps reporting
 * it, and `core/attention_gate.py` warns clients not to re-post from one. This
 * consumes only the one-shot `session.attention` edge, which is what makes
 * Android correct by construction and what iOS had to add a per-session
 * seen-store to emulate (PR #571). A browser tab that was closed shows nothing,
 * which is honest: there is no background delivery to reconcile against.
 *
 * It listens on the **user-events** channel rather than the agent bus. The
 * channel is account-wide, so a browser — the first client that routinely
 * holds several agents — is alerted about all of them, not just the one whose
 * sessions list is open. Consuming both channels would double-post. The same channel's
 * `session.attention_cleared` takes an alert away again, for every agent.
 *
 * **The user event is only a wake notice** (PROTOCOL.md "Secure channel
 * alerts"). It passes the relay, so this module reads only `session_id`,
 * `reason`, `agent_id`, `request_id` and `request_tool_kind` from it. The
 * title, the workspace, the kind and the request come from the agent's own
 * session row in this tab's cache, which the agent connection fills. With no
 * row (no connection to that agent, or a session it has not listed yet) the
 * alert has the reason-only text of the contract. An older agent still adds
 * `title`, `project_name` and the rest to the payload; they are never read.
 *
 * Web sends no `device_id` on that socket and registers no push token, so it can
 * never appear in `RoutingTable.get_user_device_ids()` and an open tab never
 * suppresses the APNs push to a phone (`relay/agent_ws.py::_handle_user_event`).
 * That is the whole of the tab-lifecycle contract: the socket stays open when
 * hidden, and the phone still rings.
 */
import type { z } from 'zod';
import { queryClient } from '../lib/queryClient';
import { queryKeys } from '../lib/queryKeys';
import type { EventEnvelope } from '../protocol/dto/envelope';
import {
  sessionEventSchema,
  sessionsChangedSchema,
  type SessionResponse,
} from '../protocol/dto/session';
import {
  sessionAttentionClearedSchema,
  sessionAttentionSchema,
} from '../protocol/dto/userEvents';
import { useNotificationPrefsStore } from '../stores/notificationPrefsStore';
import { useToastStore } from '../stores/toastStore';
import { useVisibleSessionStore } from '../stores/visibleSessionStore';
import { isValidAgentId, isValidSessionId } from '../protocol/ids';
import { anonymousAttentionContent, attentionContent } from './attentionContent';
import { attentionDelivery } from './attentionSuppression';
import {
  closeAllAttentionNotifications,
  closeAttentionNotification,
  notificationPermission,
  postAttentionNotification,
} from './notificationService';

export type AttentionOutcome =
  | 'system'
  | 'toast'
  | 'suppressed'
  | 'ignored'
  | 'deferred'
  | 'dismissed';

type AttentionPayload = z.infer<typeof sessionAttentionSchema>;

/**
 * How long an alert waits for the session row that names it, or that names its
 * request: that row comes on the agent's own socket, often just after.
 */
export const REQUEST_TITLE_WAIT_MS = 750;

/**
 * Alerts held for their row or their request title, by session. A newer alert
 * of the session replaces a held one, and a held permission alert goes once
 * the session's row named its request and then cleared (an answer from
 * another device).
 */
interface HeldAlert {
  timer: ReturnType<typeof setTimeout>;
  /** The request a permission alert is about; absent for other alerts. */
  requestId: string | undefined;
  /** A row named this request: a later row without attention is its clear. */
  seen: boolean;
}
const held = new Map<string, HeldAlert>();

function dropHeld(sessionId: string): void {
  const alert = held.get(sessionId);
  if (alert === undefined) return;
  clearTimeout(alert.timer);
  held.delete(sessionId);
}

/**
 * Handle one user-events envelope. Returns what it did, for tests and for the
 * caller's own logging; unrelated types are `ignored`. A permission alert
 * whose request title this tab can still learn is `deferred` and delivered
 * after [REQUEST_TITLE_WAIT_MS], with the title when the row came meanwhile.
 * A `session.attention_cleared` is `dismissed`: its alert closes, and a held
 * one is never delivered.
 */
export function handleAttentionEvent(envelope: EventEnvelope): AttentionOutcome {
  if (envelope.type === 'session.attention_cleared') return dismissClearedAttention(envelope);
  if (envelope.type !== 'session.attention') return 'ignored';
  const decoded = sessionAttentionSchema.safeParse(envelope.payload);
  if (!decoded.success) return 'ignored';

  const payload = decoded.data;
  // The IDs of an alert become a link into the app. One that could change the
  // shape of a path, or that no agent can have, is dropped where it enters.
  if (!isValidSessionId(payload.session_id)) return 'ignored';
  if (payload.agent_id !== undefined && !isValidAgentId(payload.agent_id)) return 'ignored';
  if (anonymousAttentionContent(payload) === null) return 'ignored';
  dropHeld(payload.session_id);
  const requestId = payload.request_id;
  // Only while this tab holds the agent's list can the row still arrive.
  const waitForRow =
    agentSessions(payload) !== undefined &&
    (rowFor(payload) === undefined ||
      (requestId !== undefined && requestTitle(payload) === undefined));
  if (waitForRow) {
    const alert: HeldAlert = {
      timer: setTimeout(() => {
        if (held.get(payload.session_id) === alert) held.delete(payload.session_id);
        deliverAttention(payload);
      }, REQUEST_TITLE_WAIT_MS),
      requestId,
      seen: false,
    };
    held.set(payload.session_id, alert);
    return 'deferred';
  }
  return deliverAttention(payload);
}

/**
 * The text of an alert: the label from the agent's row, never from the user
 * event; the reason-only text without a row.
 */
function contentFor(payload: AttentionPayload) {
  const row = rowFor(payload);
  if (row === undefined) return anonymousAttentionContent(payload);
  return attentionContent({
    reason: payload.reason,
    title: row.title,
    project_name: row.project_name,
    exit_reason: row.exit_reason,
    kind: row.kind,
    kind_label: row.kind_label,
    request_tool_kind: payload.request_tool_kind,
    request_title: requestTitle(payload),
  });
}

/**
 * The user channel's clear. The alert and the clear come on this one channel,
 * in order, so it never overtakes the alert it removes. Without it (an older
 * agent or relay), only the agent channel's `dismissResolvedAttention` clears.
 */
function dismissClearedAttention(envelope: EventEnvelope): AttentionOutcome {
  const decoded = sessionAttentionClearedSchema.safeParse(envelope.payload);
  if (!decoded.success || !isValidSessionId(decoded.data.session_id)) return 'ignored';
  dropHeld(decoded.data.session_id);
  closeAttentionNotification(decoded.data.session_id);
  return 'dismissed';
}

function deliverAttention(payload: AttentionPayload): AttentionOutcome {
  const content = contentFor(payload);
  // An unrecognised reason posts nothing, and — importantly — cancels nothing.
  // This is not how a *clear* arrives: that is its own kind,
  // `session.attention_cleared`, or a row without attention on the agent
  // channel. The only reachable input here is a reason a newer agent knows and
  // this client does not, where dismissing would kill a live alert the phone is
  // still showing. Both mobile clients return null and leave it alone.
  if (content === null) return 'ignored';

  const delivery = attentionDelivery({
    documentHidden: document.hidden,
    visibleSessionId: useVisibleSessionStore.getState().visibleSessionId,
    eventSessionId: payload.session_id,
    enabled: useNotificationPrefsStore.getState().enabled,
    permission: notificationPermission(),
  });

  switch (delivery) {
    case 'system': {
      const post: Parameters<typeof postAttentionNotification>[0] = {
        sessionId: payload.session_id,
        title: content.title,
        body: content.body,
      };
      if (payload.agent_id !== undefined) post.agentId = payload.agent_id;
      return postAttentionNotification(post) ? 'system' : 'suppressed';
    }
    case 'toast':
      useToastStore.getState().show(`${content.title} — ${content.body}`, 'info');
      return 'toast';
    default:
      return 'suppressed';
  }
}

/**
 * The title of the chat request an alert is about. The user-events payload
 * never carries it (it passes the server), so it comes from the agent's
 * session list this tab holds — present when that agent is the open one and
 * the row already names the same request.
 */
function requestTitle(payload: AttentionPayload): string | undefined {
  if (payload.request_id === undefined) return undefined;
  const request = rowFor(payload)?.attention_request;
  return request?.id === payload.request_id ? request.title : undefined;
}

/** The agent's session list this tab holds, filled by that agent's own channel. */
function agentSessions(payload: AttentionPayload): SessionResponse[] | undefined {
  if (payload.agent_id === undefined) return undefined;
  return queryClient.getQueryData<SessionResponse[]>(queryKeys.sessions(payload.agent_id));
}

function rowFor(payload: AttentionPayload): SessionResponse | undefined {
  return agentSessions(payload)?.find((row) => row.session_id === payload.session_id);
}

/**
 * Dismiss the alerts for sessions that no longer need anyone.
 *
 * The user channel's `session.attention_cleared` covers every agent, but an
 * older agent or relay sends none. The agent channel publishes the whole
 * session row on `session.updated`, and the whole list on `sessions.changed`,
 * each carrying the latched `attention` field — so an absent one is the clear.
 * Android runs exactly this as a second collector
 * (`SessionEventService.observeAttention` → `notifier.cancel`); without it a
 * notification deep-links forever to a session the user already answered from
 * their phone.
 *
 * Reading the snapshot to *dismiss* is safe in a way reading it to *post* is
 * not — the trap `attention_gate.py` warns about is re-raising an alert from a
 * latched field, and this only ever takes one away.
 */
export function dismissResolvedAttention(envelope: EventEnvelope): void {
  const sessions =
    envelope.type === 'session.updated' || envelope.type === 'session.attention'
      ? sessionEventSchema.safeParse(envelope.payload).data?.session
      : undefined;
  if (sessions !== undefined) {
    if (sessions.attention === undefined) closeAttentionNotification(sessions.session_id);
    followHeld(sessions);
    return;
  }
  if (envelope.type !== 'sessions.changed') return;
  const decoded = sessionsChangedSchema.safeParse(envelope.payload);
  if (!decoded.success) return;
  for (const session of decoded.data.sessions) {
    if (session.attention === undefined) closeAttentionNotification(session.session_id);
    followHeld(session);
  }
}

/**
 * A row without attention clears a held alert only after a row named its
 * request: rows the agent sent before the attention edge can still arrive
 * after the user event.
 */
function followHeld(row: SessionResponse): void {
  const alert = held.get(row.session_id);
  if (alert?.requestId === undefined) return;
  if (row.attention_request?.id === alert.requestId) alert.seen = true;
  else if (row.attention === undefined && alert.seen) dropHeld(row.session_id);
}

/**
 * Drop every alert this tab posted.
 *
 * Alerts are scoped to an account's agents, so they must go when the session
 * does — the teardown half of the rule iOS spent four review rounds on. Called
 * from `stopUserEvents`, which runs on sign-out and on every account handover.
 */
export function clearAttentionNotifications(): void {
  for (const alert of held.values()) clearTimeout(alert.timer);
  held.clear();
  closeAllAttentionNotifications();
}
