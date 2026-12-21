import { useEffect, useId } from 'react';
import { Modal } from '../../components/Modal';
import type { PreviewLink } from '../../previews/previewLink';
import { PREVIEW_TEXT } from '../../previews/previewText';
import { PreviewOpenStatus } from './PreviewOpenStatus';
import { usePreviewOpener } from './usePreviewOpener';

/**
 * A `localhost` link in chat output: on this device it would open this
 * device's own port, so the choice is the computer's page through a preview,
 * or the link as it is.
 */
export function PreviewLinkDialog({
  agentId,
  sessionId,
  href,
  link,
  onClose,
}: {
  agentId: string;
  sessionId: string;
  href: string;
  link: PreviewLink;
  onClose: () => void;
}) {
  const titleId = useId();
  const opener = usePreviewOpener(agentId, sessionId);
  const opened = opener.state.status === 'opened';

  useEffect(() => {
    if (opened) onClose();
  }, [opened, onClose]);

  return (
    <Modal labelledBy={titleId} onClose={onClose} className="preview-dialog">
      <h2 id={titleId}>{PREVIEW_TEXT.linkTitle}</h2>
      <div className="preview-body">
        <code className="chat-info-value">{href}</code>
        <p className="page-note">{PREVIEW_TEXT.linkHint(link.port)}</p>
        <PreviewOpenStatus agentId={agentId} state={opener.state} />
      </div>
      <div className="button-row">
        <button
          type="button"
          className="button button-primary"
          disabled={opener.state.status === 'opening'}
          onClick={() => {
            opener.open(link.port, link.path);
          }}
        >
          {PREVIEW_TEXT.openPreview}
        </button>
        <button
          type="button"
          className="button"
          onClick={() => {
            window.open(href, '_blank', 'noopener,noreferrer');
            onClose();
          }}
        >
          {PREVIEW_TEXT.openLink}
        </button>
        <button type="button" className="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </Modal>
  );
}
