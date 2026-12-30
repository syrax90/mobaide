import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useId, useState } from 'react';
import { deletePreview } from '../../api/previewRepository';
import { formatRelativeTime } from '../../chat/chatFormat';
import { CheckboxField } from '../../components/form/CheckboxField';
import { queryKeys } from '../../lib/queryKeys';
import {
  PREVIEW_TEXT,
  isBrowserRefused,
  isSecureFirst,
  previewStopErrorText,
} from '../../previews/previewText';
import type { PreviewsSettings } from '../../protocol/dto/agentSettings';
import { PREVIEWS_OFF_REASON, type PreviewGrant } from '../../protocol/dto/previews';
import type { SessionResponse } from '../../protocol/dto/session';
import { useSessionsSynced } from '../../realtime';
import { usePreviews, usePreviewsReason } from '../preview/usePreviewSupport';
import { sessionDialogLabel } from '../sessions/sessionDisplay';
import { useSessionRows } from '../terminal/useSessionRow';
import { AgentSettingsSection } from './AgentSettingsSection';
import { usePreviewsAllowedSetting, usePreviewsStrictCapability } from './useKeepAwake';

/** "Opened 5 min ago" moves on by itself this often. */
const CLOCK_MS = 60_000;

const NO_CUSTOM_TYPES: ReadonlyMap<string, string> = new Map();

function useMinuteClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
    }, CLOCK_MS);
    return () => {
      clearInterval(timer);
    };
  }, []);
  return now;
}

/**
 * Which session opened the preview, and when. `sessions` is undefined until
 * the agent sent its list: a session is "closed" only when a list lacks it.
 */
export function previewGrantDetail(
  grant: PreviewGrant,
  sessions: readonly SessionResponse[] | undefined,
  now: number,
): string {
  let from: string | null = null;
  if (grant.session_id !== undefined && sessions !== undefined) {
    const session = sessions.find((row) => row.session_id === grant.session_id);
    from =
      session === undefined
        ? PREVIEW_TEXT.sessionClosed
        : sessionDialogLabel(session, NO_CUSTOM_TYPES);
  }
  const when = formatRelativeTime(grant.created_at, now);
  const opened = when === null ? null : PREVIEW_TEXT.opened(when);
  return [from, opened].filter((part) => part !== null).join(' · ');
}

/**
 * The dev-server previews of one computer: the "Allow previews" switch, and
 * every open preview with Stop. A preview outlives the session that opened
 * it, so this is the place to stop one without a session.
 */
export function PreviewsSetting({
  agentId,
  agentName,
  status,
  encrypted,
}: {
  agentId: string;
  agentName: string;
  status: PreviewsSettings;
  /** This device is encrypted: an old "secure this computer first" is over. */
  encrypted: boolean;
}) {
  const save = usePreviewsAllowedSetting(agentId);
  const strictOptIn = usePreviewsStrictCapability(agentId).data === true;
  const strict = usePreviewsReason(agentId) === PREVIEWS_OFF_REASON.strictMode;
  const checked = save.isPending ? (save.variables ?? status.allowed) : status.allowed;
  // Strict mode: a browser can turn previews off, never on.
  const phoneOnly = strictOptIn && strict && !status.allowed;
  let error: string | null = null;
  if (save.isError) {
    if (isSecureFirst(save.error)) error = encrypted ? null : PREVIEW_TEXT.secureFirstSetting;
    else if (isBrowserRefused(save.error)) error = PREVIEW_TEXT.strictOptIn;
    else error = PREVIEW_TEXT.allowSaveFailed(agentName);
  }
  return (
    <AgentSettingsSection title={PREVIEW_TEXT.settingTitle}>
      <CheckboxField
        label={PREVIEW_TEXT.allowLabel}
        hint={PREVIEW_TEXT.allowHint(agentName)}
        checked={checked}
        disabled={save.isPending || phoneOnly}
        onChange={(on) => {
          save.mutate(on);
        }}
      />
      {phoneOnly ? (
        <p className="page-note" role="status">
          {PREVIEW_TEXT.strictOptIn}
        </p>
      ) : (
        <>
          {error !== null && (
            <p className="agent-settings-error" role="alert">
              {error}
            </p>
          )}
          <OpenPreviews agentId={agentId} encrypted={encrypted} />
        </>
      )}
    </AgentSettingsSection>
  );
}

function OpenPreviews({ agentId, encrypted }: { agentId: string; encrypted: boolean }) {
  const titleId = useId();
  const previews = usePreviews(agentId, null, true);
  // Cached rows can be older than the session of a preview.
  const synced = useSessionsSynced(agentId);
  const rows = useSessionRows(agentId);
  const sessions = synced ? rows : undefined;
  const now = useMinuteClock();
  const queryClient = useQueryClient();
  const stop = useMutation({
    mutationFn: (grant: PreviewGrant) => deletePreview(agentId, grant.id),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.previewsOfAgent(agentId) });
    },
    meta: { silent: true },
  });

  if (previews.data === undefined) {
    return previews.isError ? <p role="alert">{PREVIEW_TEXT.unreachable}</p> : null;
  }
  const { enabled, reason, grants } = previews.data;
  if (!enabled) {
    // The switch above already says that previews are turned off.
    if (reason === PREVIEWS_OFF_REASON.previewsOff) return null;
    return (
      <p className="page-note" role="status">
        {reason === PREVIEWS_OFF_REASON.strictMode
          ? PREVIEW_TEXT.strict
          : PREVIEW_TEXT.relayUnsupported}
      </p>
    );
  }
  // The preview can be gone although its Stop failed, such as when the answer was lost.
  const stopFailed = stop.isError && grants.some((grant) => grant.id === stop.variables.id);
  const stopError = !stopFailed
    ? null
    : isSecureFirst(stop.error)
      ? encrypted
        ? null
        : PREVIEW_TEXT.secureFirstSetting
      : previewStopErrorText(stop.error, stop.variables.port);
  return (
    <div className="agent-settings-group" role="group" aria-labelledby={titleId}>
      <p className="agent-settings-group-title" id={titleId}>
        {PREVIEW_TEXT.openPreviews}
      </p>
      {grants.length === 0 ? (
        <p className="field-hint">{PREVIEW_TEXT.noGrants}</p>
      ) : (
        <>
          <ul className="agent-settings-list">
            {grants.map((grant) => (
              <li key={grant.id} className="agent-settings-row">
                <div className="agent-settings-row-text">
                  <span className="agent-settings-row-title">
                    {PREVIEW_TEXT.portName(grant.port)}
                  </span>
                  <span className="field-hint">{previewGrantDetail(grant, sessions, now)}</span>
                </div>
                <button
                  type="button"
                  className="button button-danger"
                  disabled={stop.isPending}
                  aria-label={PREVIEW_TEXT.stopLabel(grant.port)}
                  onClick={() => {
                    stop.mutate(grant);
                  }}
                >
                  {PREVIEW_TEXT.stop}
                </button>
              </li>
            ))}
          </ul>
          <p className="field-hint">{PREVIEW_TEXT.openHint}</p>
        </>
      )}
      {stopError !== null && (
        <p className="agent-settings-error" role="alert">
          {stopError}
        </p>
      )}
    </div>
  );
}
