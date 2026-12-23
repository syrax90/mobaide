import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useId, useState, type FormEvent } from 'react';
import { deletePreview } from '../../api/previewRepository';
import { Modal } from '../../components/Modal';
import { queryKeys } from '../../lib/queryKeys';
import { parsePreviewPort } from '../../previews/previewLink';
import { PREVIEW_TEXT, isSecureFirst, previewStopErrorText } from '../../previews/previewText';
import { PREVIEWS_OFF_REASON, type PreviewGrant } from '../../protocol/dto/previews';
import { PreviewOpenStatus } from './PreviewOpenStatus';
import { PreviewSecureFirst } from './PreviewSecureFirst';
import { usePreviewOpener } from './usePreviewOpener';
import { usePreviews } from './usePreviewSupport';

interface PreviewDialogProps {
  agentId: string;
  sessionId: string;
  /** `capabilities.preview` of the agent: undefined while the probe runs. */
  agentSupport: { data: boolean | undefined; isError: boolean; refetch: () => unknown };
  /** The agent list says the computer is in strict mode. */
  strictMode: boolean;
  onOpenAgentSettings: (() => void) | null;
  onClose: () => void;
}

/**
 * The dev-server previews of the session's computer: the ports the session
 * listens on, the open previews with Open and Stop, and any other port. Each
 * Open makes (or reuses) the grant, asks the relay for a launch link and
 * shows it in a new browser tab: never inside this app.
 */
export function PreviewDialog({
  agentId,
  sessionId,
  agentSupport,
  strictMode,
  onOpenAgentSettings,
  onClose,
}: PreviewDialogProps) {
  const titleId = useId();
  const supported = agentSupport.data === true && !strictMode;
  const previews = usePreviews(agentId, sessionId, supported);
  const opener = usePreviewOpener(agentId, sessionId);
  const queryClient = useQueryClient();
  const [portText, setPortText] = useState('');
  const [portError, setPortError] = useState<string | null>(null);
  const stop = useMutation({
    mutationFn: (grant: PreviewGrant) => deletePreview(agentId, grant.id),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.previewsOfAgent(agentId) });
    },
    meta: { silent: true },
  });
  const stopError =
    stop.isError && !isSecureFirst(stop.error)
      ? previewStopErrorText(stop.error, stop.variables.port)
      : null;
  const busy = opener.state.status === 'opening';
  // An "update" answer may predate an agent update: each open asks again,
  // and shows Checking from the first paint until the answer comes.
  const [rechecking, setRechecking] = useState(() => agentSupport.data === false);
  const refetchAgent = agentSupport.refetch;
  const [recheck] = useState(() => rechecking);
  useEffect(() => {
    if (!recheck) return;
    void Promise.resolve(refetchAgent()).finally(() => {
      setRechecking(false);
    });
  }, [recheck, refetchAgent]);

  const openPort = (port: number) => {
    stop.reset();
    opener.open(port, null);
  };

  const submitPort = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const port = parsePreviewPort(portText);
    if (port === null) {
      setPortError(PREVIEW_TEXT.portOutOfRange);
      return;
    }
    setPortError(null);
    openPort(port);
  };

  let body;
  if (strictMode) {
    body = <p role="status">{PREVIEW_TEXT.strict}</p>;
  } else if (agentSupport.data === undefined || rechecking) {
    body = agentSupport.isError ? (
      <Unreachable onRetry={() => void agentSupport.refetch()} />
    ) : (
      <p className="page-note" role="status">
        {PREVIEW_TEXT.checking}
      </p>
    );
  } else if (!agentSupport.data) {
    body = <p role="status">{PREVIEW_TEXT.outdated}</p>;
  } else if (previews.data === undefined) {
    body = previews.isError ? (
      <Unreachable onRetry={() => void previews.refetch()} />
    ) : (
      <p className="page-note" role="status">
        {PREVIEW_TEXT.checking}
      </p>
    );
  } else if (!previews.data.enabled) {
    const reason = previews.data.reason;
    if (reason === PREVIEWS_OFF_REASON.previewsOff) {
      body = (
        <div className="preview-off">
          <p role="status">{PREVIEW_TEXT.off}</p>
          {onOpenAgentSettings !== null && (
            <button type="button" className="button" onClick={onOpenAgentSettings}>
              {PREVIEW_TEXT.offAction}
            </button>
          )}
        </div>
      );
    } else if (reason === PREVIEWS_OFF_REASON.strictMode) {
      body = <p role="status">{PREVIEW_TEXT.strict}</p>;
    } else {
      body = <p role="status">{PREVIEW_TEXT.relayUnsupported}</p>;
    }
  } else {
    const { candidates, grants } = previews.data;
    body = (
      <>
        <section className="preview-section" aria-labelledby={`${titleId}-detected`}>
          <h3 id={`${titleId}-detected`} className="field-label">
            {PREVIEW_TEXT.detected}
          </h3>
          {candidates.length === 0 ? (
            <p className="page-note">{PREVIEW_TEXT.noCandidates}</p>
          ) : (
            <ul className="preview-list">
              {candidates.map((candidate) => (
                <li key={candidate.port} className="preview-row">
                  <span className="preview-port">{candidate.port}</span>
                  <span className="preview-detail">{candidate.process_name}</span>
                  <button
                    type="button"
                    className="button"
                    disabled={busy}
                    aria-label={`Open port ${String(candidate.port)}`}
                    onClick={() => {
                      openPort(candidate.port);
                    }}
                  >
                    {PREVIEW_TEXT.open}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section className="preview-section" aria-labelledby={`${titleId}-grants`}>
          <h3 id={`${titleId}-grants`} className="field-label">
            {PREVIEW_TEXT.openPreviews}
          </h3>
          {grants.length === 0 ? (
            <p className="page-note">{PREVIEW_TEXT.noGrants}</p>
          ) : (
            <ul className="preview-list">
              {grants.map((grant) => (
                <li key={grant.id} className="preview-row">
                  <span className="preview-port">{grant.port}</span>
                  <span className="preview-detail" />
                  <button
                    type="button"
                    className="button"
                    disabled={busy}
                    aria-label={`Open port ${String(grant.port)}`}
                    onClick={() => {
                      openPort(grant.port);
                    }}
                  >
                    {PREVIEW_TEXT.open}
                  </button>
                  <button
                    type="button"
                    className="button button-danger"
                    disabled={stop.isPending && stop.variables.id === grant.id}
                    aria-label={PREVIEW_TEXT.stopLabel(grant.port)}
                    onClick={() => {
                      // One refusal at a time: a failed Open must not stay beside this one.
                      if (opener.state.status === 'error') opener.reset();
                      stop.mutate(grant);
                    }}
                  >
                    {PREVIEW_TEXT.stop}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
        <form className="preview-section preview-port-form" onSubmit={submitPort} noValidate>
          <label className="field-label" htmlFor={`${titleId}-port`}>
            {PREVIEW_TEXT.anotherPort}
          </label>
          <div className="preview-port-row">
            <input
              id={`${titleId}-port`}
              className="field-input"
              inputMode="numeric"
              autoComplete="off"
              placeholder="5173"
              aria-invalid={portError !== null}
              aria-describedby={portError !== null ? `${titleId}-port-error` : undefined}
              value={portText}
              onChange={(event) => {
                setPortText(event.target.value);
                setPortError(null);
              }}
            />
            <button type="submit" className="button button-primary" disabled={busy}>
              {PREVIEW_TEXT.open}
            </button>
          </div>
          {portError !== null && (
            <p className="field-error" id={`${titleId}-port-error`} role="alert">
              {portError}
            </p>
          )}
        </form>
        {stop.isError && isSecureFirst(stop.error) && <PreviewSecureFirst agentId={agentId} />}
        {stopError !== null && (
          <p className="agent-settings-error" role="alert">
            {stopError}
          </p>
        )}
        <PreviewOpenStatus agentId={agentId} state={opener.state} />
      </>
    );
  }

  return (
    <Modal labelledBy={titleId} onClose={onClose} className="preview-dialog">
      <h2 id={titleId}>{PREVIEW_TEXT.title}</h2>
      <div className="preview-body">
        {body}
        <p className="page-note">{PREVIEW_TEXT.note}</p>
      </div>
      <div className="button-row">
        <button type="button" className="button" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  );
}

function Unreachable({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="preview-off">
      <p role="alert">{PREVIEW_TEXT.unreachable}</p>
      <button type="button" className="button" onClick={onRetry}>
        {PREVIEW_TEXT.retry}
      </button>
    </div>
  );
}
