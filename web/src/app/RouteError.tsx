import { onlineManager } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { isRouteErrorResponse, useRouteError } from 'react-router';

/** When this tab last reloaded itself, in `sessionStorage`. */
const RELOAD_KEY = 'mobaide-chunk-reload';
const RELOAD_INTERVAL_MS = 60_000;

/** Vite reports the error of a chunk that did not load here, then throws the same object. */
const chunkErrors = new WeakSet<Error>();
window.addEventListener('vite:preloadError', (event) => {
  chunkErrors.add(event.payload);
});

/**
 * At most one reload a minute, so a chunk that still fails ends on the error
 * screen and not in a loop. No reload without storage, which holds that limit,
 * or without a connection, where the browser's own error page would replace the app.
 */
function claimReload(): boolean {
  if (!navigator.onLine || !onlineManager.isOnline()) return false;
  try {
    const last = Number(sessionStorage.getItem(RELOAD_KEY));
    if (Date.now() - last < RELOAD_INTERVAL_MS) return false;
    sessionStorage.setItem(RELOAD_KEY, String(Date.now()));
    return true;
  } catch {
    return false;
  }
}

export function RouteError() {
  const error = useRouteError();
  // A release replaces the hashed chunks, so a tab from before it cannot load a
  // lazy screen it has not opened yet. The router has committed the new address
  // by now: a reload opens the screen that the user asked for.
  const [reloading, setReloading] = useState(
    () => error instanceof Error && chunkErrors.has(error),
  );
  useEffect(() => {
    if (!reloading) return;
    if (claimReload()) window.location.reload();
    else setReloading(false);
  }, [reloading]);

  if (reloading) {
    return (
      <div className="splash" role="status" aria-live="polite">
        Loading…
      </div>
    );
  }

  const notFound = isRouteErrorResponse(error) && error.status === 404;
  return (
    <main className="error-screen">
      <h1>{notFound ? 'Page not found' : 'Something went wrong'}</h1>
      <p>
        {notFound
          ? 'The address you followed does not exist.'
          : 'An unexpected error occurred. Reload the page to continue.'}
      </p>
      <a href="/">Back to home</a>
    </main>
  );
}
