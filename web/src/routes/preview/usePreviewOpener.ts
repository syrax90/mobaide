import { useCallback, useEffect, useRef, useState } from 'react';
import { createPreview, launchPreview } from '../../api/previewRepository';
import { isSecureFirst, previewErrorText } from '../../previews/previewText';

export type PreviewOpenState =
  | { status: 'idle' }
  | { status: 'opening'; port: number }
  | { status: 'opened'; port: number }
  /** `secureFirst`: the way out is to encrypt this device, not to try again. */
  | { status: 'error'; message: string; secureFirst: boolean }
  /** The browser refused the new tab: the dialog shows the launch link for one more click. */
  | { status: 'blocked'; url: string };

const OPENING_TEXT = 'Opening preview…';

/**
 * Only a link of the relay's preview hosts may load in the tab: never a
 * script URL, never this app's own origin. The tab starts as this app's
 * `about:blank`, so anything else would run as the app.
 */
function isLaunchUrl(url: string): boolean {
  try {
    const parsed = new URL(url);
    return (
      (parsed.protocol === 'https:' || parsed.protocol === 'http:') &&
      parsed.origin !== window.location.origin
    );
  } catch {
    return false;
  }
}

/**
 * Opens a preview in a new browser tab. `open` must run inside the click (or
 * submit) handler: the tab opens at once, while the browser still counts the
 * user's gesture, and gets the launch link when the calls answer. A tab
 * opened after an `await` is blocked by Safari, Firefox and Chrome on iOS.
 * The launch link is never stored or logged: it works once, for 60 s.
 */
export function usePreviewOpener(agentId: string, sessionId: string | null) {
  const [state, setState] = useState<PreviewOpenState>({ status: 'idle' });
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const open = useCallback(
    (port: number, path: string | null) => {
      // `noopener` would return no handle, so the opener is cut by hand.
      const tab = window.open('about:blank', '_blank');
      if (tab !== null) {
        try {
          tab.opener = null;
          tab.document.title = OPENING_TEXT;
          tab.document.body.textContent = OPENING_TEXT;
        } catch {
          // A browser that already isolated the tab: nothing to write.
        }
      }
      setState({ status: 'opening', port });
      void (async () => {
        try {
          const grant = await createPreview(agentId, port, sessionId);
          const { url } = await launchPreview(agentId, grant.id, path);
          if (!isLaunchUrl(url)) throw new Error('The server sent an unusable preview link.');
          if (tab !== null && !tab.closed) {
            tab.location.replace(url);
            if (mounted.current) setState({ status: 'opened', port });
          } else if (mounted.current) {
            setState({ status: 'blocked', url });
          }
        } catch (error) {
          tab?.close();
          if (mounted.current) {
            setState({
              status: 'error',
              message: previewErrorText(error, port),
              secureFirst: isSecureFirst(error),
            });
          }
        }
      })();
    },
    [agentId, sessionId],
  );

  const reset = useCallback(() => {
    setState({ status: 'idle' });
  }, []);

  return { state, open, reset };
}
