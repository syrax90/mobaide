/**
 * Attention reason → notification copy.
 *
 * A cross-client contract, not a web string table: the same five pairs, and
 * the permission phrases by tool kind, are spelled in `ios/Mobaide/Notifications/AttentionContent.swift`,
 * `android/.../notifications/AttentionNotifier.kt` and
 * `central_server/central_server/push/content.py` (which is what an iPhone gets
 * over APNs). A phone and a browser watching the same session must say the same
 * thing, down to the em dashes, so `attentionContent.test.ts` asserts these
 * literally rather than through a helper.
 *
 * An absent or unrecognised reason returns `null`, and every client treats that
 * as "post nothing" — a newer agent reason must not surface as an empty alert.
 *
 * The label (title, workspace, kind) and the request title come only from the
 * agent's own session row. Without a row, `anonymousAttentionContent` gives the
 * reason-only text.
 */

/**
 * Used when a session row has neither a title nor a workspace, and names no
 * `kind` — an agent too old to send one only alerted for Claude sessions.
 */
export const FALLBACK_LABEL = 'Claude session';

const KIND_FALLBACK_LABELS: Readonly<Record<string, string>> = {
  claude: 'Claude session',
  codex: 'Codex session',
  antigravity: 'Antigravity session',
  opencode: 'OpenCode session',
  copilot: 'GitHub Copilot session',
  cursor: 'Cursor session',
  junie: 'Junie session',
  pi: 'Pi session',
  auto_scan: 'Auto Scan session',
  shell: 'Terminal session',
};

export interface AttentionSource {
  reason?: string;
  title?: string;
  project_name?: string;
  exit_reason?: string;
  kind?: string;
  kind_label?: string;
  /** The ACP tool kind of the chat request the alert is about. */
  request_tool_kind?: string;
  /** That request's own title, when this client knows it. */
  request_title?: string;
}

/** What a chat request asks for, by its ACP tool kind. */
const PERMISSION_PHRASES: Readonly<Record<string, string>> = {
  execute: 'wants to run a command',
  edit: 'wants to edit files',
  delete: 'wants to delete files',
  move: 'wants to move files',
  read: 'wants to read files',
  search: 'wants to search files',
  fetch: 'wants to fetch from the web',
};

/**
 * "<label> wants to run a command", then the request's own title on a second
 * line when it is known. No request: the plain approval text.
 */
function permissionBody(label: string, source: AttentionSource): string {
  const kind = source.request_tool_kind;
  if (kind === undefined || kind === '') return `${label} is waiting for your approval`;
  const phrase = Object.hasOwn(PERMISSION_PHRASES, kind)
    ? PERMISSION_PHRASES[kind]
    : 'is waiting for your approval';
  const title = source.request_title?.trim() ?? '';
  return title === '' ? `${label} ${phrase}` : `${label} ${phrase}\n${title}`;
}

/** The label for a session with neither a title nor a workspace. */
function fallbackLabel(source: AttentionSource): string {
  const kind = source.kind;
  if (kind === undefined || kind === '') return FALLBACK_LABEL;
  const known = Object.hasOwn(KIND_FALLBACK_LABELS, kind) ? KIND_FALLBACK_LABELS[kind] : undefined;
  if (known !== undefined) return known;
  const custom = source.kind_label;
  if (custom !== undefined && custom.trim() !== '') return `${custom} session`;
  return 'Agent session';
}

export interface AttentionNotification {
  title: string;
  body: string;
}

/** `title` → `project_name` → the fallback, each only when non-blank. */
export function attentionLabel(source: AttentionSource): string {
  if (source.title !== undefined && source.title.trim() !== '') return source.title;
  if (source.project_name !== undefined && source.project_name.trim() !== '') {
    return source.project_name;
  }
  return fallbackLabel(source);
}

/**
 * How the reason-only text names the session. It names nothing that the relay
 * could read: PROTOCOL.md "Secure channel alerts".
 */
const ANONYMOUS_LABEL = 'A session';

/**
 * The alert for a session that this client has no row for (PROTOCOL.md
 * "Secure channel alerts"): built from the reason and the tool kind only, with
 * the table that the relay uses for the push text. A title, a workspace or a
 * kind in the same payload is never read: the account-wide event passes the
 * relay.
 */
export function anonymousAttentionContent(source: {
  reason?: string;
  request_tool_kind?: string;
}): AttentionNotification | null {
  if (source.reason === 'ended') return { title: 'Session ended', body: 'A session ended' };
  return attentionContent({
    reason: source.reason,
    title: ANONYMOUS_LABEL,
    request_tool_kind: source.request_tool_kind,
  });
}

export function attentionContent(source: AttentionSource): AttentionNotification | null {
  const label = attentionLabel(source);
  switch (source.reason) {
    case 'awaiting_permission':
      return { title: 'Permission needed', body: permissionBody(label, source) };
    case 'awaiting_os_permission':
      return {
        title: 'Action needed on your Mac',
        body: `${label} is paused — your Mac is asking to allow file access. Approve it on the Mac to continue.`,
      };
    case 'turn_finished':
      return { title: 'Your move', body: `${label} finished its turn — tap to continue` };
    case 'turn_failed':
      return {
        title: 'Turn failed',
        body: `${label} hit an error — tap to see what happened`,
      };
    case 'ended': {
      // `exit_reason` is the human-readable end cause, and it participates in
      // the title only when it says something: a session can end with none.
      const reason = source.exit_reason;
      const suffix = reason !== undefined && reason.trim() !== '' ? ` (${reason})` : '';
      return { title: `Session ended${suffix}`, body: label };
    }
    default:
      return null;
  }
}
