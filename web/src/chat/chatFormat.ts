import type { BackgroundWork, ChatPlanMeter, ChatRetry, ChatState } from './chatWire';

/** "12s", "3m 05s", "1h 02m". */
export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  if (hours > 0) return `${String(hours)}h ${String(minutes).padStart(2, '0')}m`;
  if (minutes > 0) return `${String(minutes)}m ${String(seconds).padStart(2, '0')}s`;
  return `${String(seconds)}s`;
}

/** "Just now", "5 min ago", "3 h ago", "Yesterday", "4 days ago", or a date. */
export function formatRelativeTime(iso: string, now: number): string | null {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return null;
  const minutes = Math.floor((now - then) / 60_000);
  if (minutes < 1) return 'Just now';
  if (minutes < 60) return `${String(minutes)} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${String(hours)} h ago`;
  const days = Math.floor(hours / 24);
  if (days === 1) return 'Yesterday';
  if (days < 7) return `${String(days)} days ago`;
  return new Date(then).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}

/** "5:30 PM" today, else "Nov 22, 5:30 PM", in the device's time zone. */
export function formatClockTime(iso: string, now: number): string | null {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return null;
  const date = new Date(then);
  const time = date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  if (date.toDateString() === new Date(now).toDateString()) return time;
  const day = date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  return `${day}, ${time}`;
}

/** The plan limits that have not reset yet: after its reset, a used percent is out of date. */
export function currentPlanMeters(meters: readonly ChatPlanMeter[], now: number): ChatPlanMeter[] {
  // An unreadable time compares false, so the meter stays.
  return meters.filter((meter) => !(meter.resets_at !== null && Date.parse(meter.resets_at) <= now));
}

/** The limit the top bar warns about: the fullest one at warning level. */
export function planAlert(meters: readonly ChatPlanMeter[]): ChatPlanMeter | null {
  let alert: ChatPlanMeter | null = null;
  for (const meter of meters) {
    if (meter.level !== 'ok' && (alert === null || meter.percent > alert.percent)) alert = meter;
  }
  return alert;
}

/** "5h", "7d". */
export function shortWindow(minutes: number): string {
  if (minutes % 1440 === 0) return `${String(minutes / 1440)}d`;
  if (minutes % 60 === 0) return `${String(minutes / 60)}h`;
  return `${String(minutes)}m`;
}

export function formatTokens(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
  if (value >= 1000) return `${(value / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  return String(Math.round(value));
}

export function formatCost(amount: number, currency: string): string {
  try {
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency: currency === '' ? 'USD' : currency,
      maximumFractionDigits: amount < 1 ? 3 : 2,
    }).format(amount);
  } catch {
    return `${amount.toFixed(2)} ${currency}`;
  }
}

/** `/a/b/file.ts` → `{ dir: '/a/b/', name: 'file.ts' }`, for either separator. */
export function splitPath(path: string): { dir: string; name: string } {
  const cut = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  return cut === -1 ? { dir: '', name: path } : { dir: path.slice(0, cut + 1), name: path.slice(cut + 1) };
}

export type StatusTone = 'muted' | 'accent' | 'danger';

export interface StatusLine {
  text: string;
  tone: StatusTone;
  /** What screen readers announce; by default the text without the ticking elapsed time. */
  spoken?: string;
}

/** The top bar's second line, first match wins. */
export function chatStatusLine(
  state: ChatState,
  live: boolean,
  gone: boolean,
  now: number,
  reconnecting = 'Reconnecting…',
): StatusLine {
  if (gone || state.status === 'stopped') return { text: 'Session closed', tone: 'muted' };
  if (!live) return { text: reconnecting, tone: 'muted' };
  if (state.requests.length > 0) return { text: 'Waiting for you', tone: 'accent' };
  if (state.status === 'starting') return { text: 'Starting…', tone: 'muted' };
  if (state.status === 'loading') return { text: 'Opening the session…', tone: 'muted' };
  if (state.cancelling) return { text: 'Stopping…', tone: 'muted' };
  if (state.status === 'running') {
    if (state.retry !== null) {
      const text = retryStatusText(state.retry);
      return { text, tone: 'muted', spoken: text };
    }
    const started = state.turn_started_at === null ? Number.NaN : Date.parse(state.turn_started_at);
    // The turn waits only on background work it started (a Copilot async shell).
    const label = state.background === 'waiting' ? BACKGROUND_TEXT.waiting : 'Working';
    return {
      text: Number.isNaN(started) ? label : `${label} · ${formatElapsed(now - started)}`,
      tone: 'muted',
    };
  }
  if (state.status === 'error') return { text: 'Stopped', tone: 'danger' };
  if (state.background !== null) return { text: BACKGROUND_TEXT[state.background], tone: 'muted' };
  return { text: 'Ready', tone: 'muted' };
}

/**
 * "Retry 2 at 5:30 PM · Rate limit": the model call failed and the agent retries it then.
 * The time comes first: a narrow header cuts the end of the line.
 */
export function retryStatusText(retry: ChatRetry): string {
  const reason =
    retry.reason === 'rate_limit'
      ? 'Rate limit'
      : retry.reason === 'overloaded'
        ? 'Model overloaded'
        : // Not the agent's message: it can be long.
          'Model error';
  const at = retry.retry_at === null ? Number.NaN : Date.parse(retry.retry_at);
  const time = Number.isNaN(at)
    ? ''
    : ` at ${new Date(at).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}`;
  return `Retry ${String(retry.attempt)}${time} · ${reason}`;
}

/** The turn ended but left work running; the composer still takes a message. */
const BACKGROUND_TEXT: Record<BackgroundWork, string> = {
  working: 'Working in background',
  waiting: 'Background task',
};
