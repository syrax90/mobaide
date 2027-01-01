import { useId, useState } from 'react';
import type { ChatResult, ChatSessionModel } from '../../chat/chatModel';
import { formatClockTime } from '../../chat/chatFormat';
import type { ChatLimitWait, ChatPlanEntry, ChatQueued } from '../../chat/chatWire';
import { useToastStore } from '../../stores/toastStore';
import { CheckIcon, ChevronIcon, CircleIcon, CrossIcon, SendIcon } from './ChatIcons';

export function toastFailure(result: ChatResult, prefix: string): void {
  if (result.ok) return;
  useToastStore.getState().show(`${prefix}: ${result.error}`, 'error');
}

export function PlanBar({ plan }: { plan: readonly ChatPlanEntry[] }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  if (plan.length === 0) return null;
  const done = plan.filter((entry) => entry.status === 'completed').length;
  const current = plan.find((entry) => entry.status === 'in_progress');
  return (
    <section className="chat-plan" aria-label="Plan">
      <button
        type="button"
        className="chat-plan-head"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => {
          setOpen((value) => !value);
        }}
      >
        <span className="chat-plan-progress">
          Plan · {done}/{plan.length}
        </span>
        {current !== undefined && <span className="chat-plan-current">{current.content}</span>}
        <span className={`chat-chevron${open ? ' chat-chevron-open' : ''}`}>
          <ChevronIcon />
        </span>
      </button>
      {open && <PlanList id={listId} plan={plan} />}
    </section>
  );
}

export function PlanList({
  id,
  plan,
  className,
}: {
  id: string;
  plan: readonly ChatPlanEntry[];
  className?: string;
}) {
  return (
    <ol className={className === undefined ? 'chat-plan-list' : `chat-plan-list ${className}`} id={id}>
      {plan.map((entry, index) => (
        <li key={index} className={`chat-plan-entry chat-plan-${entry.status}`}>
          <span className="chat-plan-mark" aria-hidden="true">
            {entry.status === 'completed' ? (
              <CheckIcon />
            ) : entry.status === 'in_progress' ? (
              <span className="chat-plan-active" />
            ) : (
              <CircleIcon />
            )}
          </span>
          <span className="chat-plan-text">{entry.content}</span>
          <span className="visually-hidden">
            {entry.status === 'completed'
              ? '(done)'
              : entry.status === 'in_progress'
                ? '(in progress)'
                : '(to do)'}
          </span>
        </li>
      ))}
    </ol>
  );
}

const ALREADY_SENT = 'This message was already sent';

export function QueueList({
  model,
  queue,
  live,
  canSteer,
  limitWait = null,
  onRemoved,
}: {
  model: ChatSessionModel;
  queue: readonly ChatQueued[];
  live: boolean;
  /** The agent takes a queued message now ("Send now"): into the running turn, or because the queue is held. */
  canSteer: boolean;
  /** The queued continue that waits for a usage limit to reset. */
  limitWait?: ChatLimitWait | null;
  /** A message the user removed from the queue, by its queue id. */
  onRemoved?: (queueId: string) => void;
}) {
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  if (queue.length === 0) return null;
  const run = (id: string, action: Promise<ChatResult>, failure: string, done?: () => void) => {
    setBusy((current) => new Set(current).add(id));
    void action.then((result) => {
      setBusy((current) => {
        const next = new Set(current);
        next.delete(id);
        return next;
      });
      if (result.ok) done?.();
      else if (result.error !== ALREADY_SENT) toastFailure(result, failure);
    });
  };
  return (
    <ul className="chat-queue" aria-label="Queued messages">
      {queue.map((entry) =>
        entry.id === limitWait?.queue_id ? (
          <li key={entry.id} className="chat-queue-row">
            <span className="chat-queue-label">Auto-continue</span>
            <span className="chat-queue-text chat-queue-text-wrap">
              {limitWaitText(limitWait.continues_at)}
            </span>
            <button
              type="button"
              className="chat-icon-button"
              aria-label="Cancel automatic continue"
              title="Cancel automatic continue"
              disabled={!live || busy.has(entry.id)}
              onClick={() => {
                run(entry.id, model.dequeue(entry.id), 'Could not cancel the automatic continue');
              }}
            >
              <CrossIcon />
            </button>
          </li>
        ) : (
        <li key={entry.id} className="chat-queue-row">
          <span className="chat-queue-label">Queued</span>
          <span className="chat-queue-text">
            {entry.text === '' ? `${String(entry.images)} image(s)` : entry.text}
          </span>
          {canSteer && (
            <button
              type="button"
              className="chat-icon-button"
              aria-label="Send now"
              title="Send now"
              disabled={!live || busy.has(entry.id)}
              onClick={() => {
                run(entry.id, model.steer(entry.id), 'Could not send the message now');
              }}
            >
              <SendIcon />
            </button>
          )}
          <button
            type="button"
            className="chat-icon-button"
            aria-label="Remove from queue"
            title="Remove from queue"
            disabled={!live || busy.has(entry.id)}
            onClick={() => {
              run(entry.id, model.dequeue(entry.id), 'Could not remove the message', () => onRemoved?.(entry.id));
            }}
          >
            <CrossIcon />
          </button>
        </li>
        ),
      )}
    </ul>
  );
}

function limitWaitText(continuesAt: string): string {
  const at = formatClockTime(continuesAt, Date.now());
  return at === null
    ? 'Usage limit reached. Continues automatically when it resets.'
    : `Usage limit reached. Continues automatically at ${at}.`;
}
