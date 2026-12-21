/**
 * Immersive mode — fullscreen plus the Keyboard Lock API, the only way a web
 * page can receive Ctrl+W, Ctrl+T, Ctrl+N and F11 at all.
 *
 * Chromium-only and feature-detected: `navigator.keyboard` does not exist in
 * Firefox or Safari, and the toggle simply is not rendered there. The API is
 * available only while JavaScript-initiated fullscreen is active
 * (https://developer.chrome.com/docs/capabilities/web-apis/keyboard-lock).
 *
 * Chrome announced a permission prompt for this in 131 and then **did not ship
 * it** — the experiment showed no benefit on scam sites and caused confusion on
 * legitimate ones (https://developer.chrome.com/blog/keyboard-lock-pointer-lock-permission).
 * So there is no prompt to design around; the `NotAllowedError` branch below
 * still matters for every other refusal.
 *
 * `lock()` runs **before** `requestFullscreen()`, which is the WICG
 * recommendation. That ordering would be a liability if a permission prompt did
 * appear — awaiting it would likely consume the transient user activation
 * `requestFullscreen()` needs — which is exactly why the paragraph above is
 * worth keeping accurate.
 *
 * With no argument every key is captured, Escape included — leaving fullscreen
 * then needs a press-and-hold, which is the documented Chrome behaviour and the
 * whole point: an Esc that exits the browser chrome is an Esc the TUI never got.
 *
 * Immersive mode outlives the view, like the chat's plain full screen: the
 * terminal view remounts on every session switch, and full screen stays on
 * through it. The new view takes the lock again, or Esc would leave full
 * screen instead of reaching the TUI. `lock()` needs no user activation, only
 * the full screen this page already holds.
 */
import { useCallback, useEffect, useState } from 'react';

interface KeyboardLockApi {
  lock: (keyCodes?: string[]) => Promise<void>;
  unlock: () => void;
}

function keyboardApi(): KeyboardLockApi | null {
  if (typeof navigator === 'undefined') return null;
  const candidate = (navigator as Navigator & { keyboard?: KeyboardLockApi }).keyboard;
  return candidate !== undefined && typeof candidate.lock === 'function' ? candidate : null;
}

/** Set by a successful `enter()`; cleared when this page leaves full screen. */
let immersive = false;
let watchingFullscreen = false;

/** Once per page, so leaving full screen clears the flag with no view mounted. */
function watchFullscreenExit(): void {
  if (watchingFullscreen) return;
  watchingFullscreen = true;
  document.addEventListener('fullscreenchange', () => {
    if (document.fullscreenElement === null) immersive = false;
  });
}

function resumesImmersive(): boolean {
  return immersive && typeof document !== 'undefined' && document.fullscreenElement !== null;
}

export function keyboardLockSupported(): boolean {
  return keyboardApi() !== null && typeof document !== 'undefined';
}

export interface KeyboardLockControls {
  supported: boolean;
  active: boolean;
  error: string | null;
  enter: () => void;
  exit: () => void;
}

export function useKeyboardLock(): KeyboardLockControls {
  const [active, setActive] = useState(resumesImmersive);
  const [error, setError] = useState<string | null>(null);
  const supported = keyboardLockSupported();

  // Leaving fullscreen by any route — Esc held down, the window chrome, another
  // page — has to release the lock, or the next tab keeps eating Ctrl+W.
  useEffect(() => {
    if (!supported) return undefined;
    const onFullscreenChange = (): void => {
      if (document.fullscreenElement === null) {
        keyboardApi()?.unlock();
        setActive(false);
      }
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    return () => {
      document.removeEventListener('fullscreenchange', onFullscreenChange);
    };
  }, [supported]);

  useEffect(() => {
    // A later `lock()` rejects the pending one (StrictMode's second mount, or a
    // quick second switch), so only this view's own failure clears the state.
    let cancelled = false;
    const api = keyboardApi();
    if (api !== null && resumesImmersive()) {
      api.lock().catch(() => {
        if (cancelled) return;
        immersive = false;
        setActive(false);
      });
    }
    return () => {
      cancelled = true;
      keyboardApi()?.unlock();
    };
  }, []);

  const enter = useCallback(() => {
    const api = keyboardApi();
    if (api === null) return;
    setError(null);
    void api
      .lock()
      .then(() => document.documentElement.requestFullscreen())
      .then(() => {
        watchFullscreenExit();
        immersive = true;
        setActive(true);
      })
      .catch((cause: unknown) => {
        api.unlock();
        immersive = false;
        setActive(false);
        setError(
          cause instanceof Error && cause.name === 'NotAllowedError'
            ? 'Your browser refused keyboard capture for this page.'
            : 'Could not enter immersive mode.',
        );
      });
  }, []);

  const exit = useCallback(() => {
    keyboardApi()?.unlock();
    immersive = false;
    setActive(false);
    if (document.fullscreenElement !== null) {
      void document.exitFullscreen().catch(() => undefined);
    }
  }, []);

  return { supported, active, error, enter, exit };
}
