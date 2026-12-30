/**
 * The two page-lifecycle edges that a socket owner must act on.
 *
 * Since Chrome 148 a page with WebSockets can enter the back/forward cache.
 * A socket whose HTTP upgrade is still pending then stays pending in the
 * cached page until Chrome gives up after 240 s, because the connect deadline
 * is a page timer and a cached page runs no timers. Chrome lets one handshake
 * per host wait at a time, so every socket of the next page in the tab queues
 * behind it. `pagehide` is the last moment the page can close it.
 */
export type PageSignal = (listener: () => void) => () => void;

/** Calls the listener on `pagehide`: a navigation, a close, or entry to the cache. */
export const onPageHide: PageSignal = (listener) => {
  if (typeof window === 'undefined') return () => undefined;
  window.addEventListener('pagehide', listener);
  return () => {
    window.removeEventListener('pagehide', listener);
  };
};

/** Calls the listener when the page comes back from the back/forward cache. */
export const onPageRestore: PageSignal = (listener) => {
  if (typeof window === 'undefined') return () => undefined;
  const handler = (event: PageTransitionEvent): void => {
    if (event.persisted) listener();
  };
  window.addEventListener('pageshow', handler);
  return () => {
    window.removeEventListener('pageshow', handler);
  };
};
