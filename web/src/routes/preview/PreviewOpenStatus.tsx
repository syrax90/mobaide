import { PREVIEW_TEXT } from '../../previews/previewText';
import { PreviewSecureFirst } from './PreviewSecureFirst';
import type { PreviewOpenState } from './usePreviewOpener';

/** What the last Open did: a wait, a refusal, or the link to click when the browser blocked the tab. */
export function PreviewOpenStatus({ agentId, state }: { agentId: string; state: PreviewOpenState }) {
  switch (state.status) {
    case 'idle':
    case 'opened':
      return null;
    case 'opening':
      return (
        <p className="page-note" role="status">
          {PREVIEW_TEXT.opening}
        </p>
      );
    case 'error':
      return state.secureFirst ? (
        <PreviewSecureFirst agentId={agentId} />
      ) : (
        <p className="agent-settings-error" role="alert">
          {state.message}
        </p>
      );
    case 'blocked':
      return (
        <p role="status">
          {PREVIEW_TEXT.blocked}{' '}
          <a href={state.url} target="_blank" rel="noopener noreferrer">
            {PREVIEW_TEXT.blockedLink}
          </a>
        </p>
      );
  }
}
