import { act, cleanup, fireEvent, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { useKeyboardLock } from './useKeyboardLock';

/** Call order matters: `lock()` runs before `requestFullscreen()`, per WICG. */
let calls: string[];
let lockResult: () => Promise<void>;
let inFullscreen: boolean;

/** jsdom implements none of this; the whole API surface is a stub. */
function stubImmersiveApis(): void {
  Object.defineProperty(navigator, 'keyboard', {
    configurable: true,
    value: {
      lock: (): Promise<void> => {
        calls.push('lock');
        return lockResult();
      },
      unlock: (): void => {
        calls.push('unlock');
      },
    },
  });
  Object.defineProperty(document.documentElement, 'requestFullscreen', {
    configurable: true,
    value: (): Promise<void> => {
      calls.push('requestFullscreen');
      inFullscreen = true;
      return Promise.resolve();
    },
  });
  Object.defineProperty(document, 'exitFullscreen', {
    configurable: true,
    value: (): Promise<void> => {
      calls.push('exitFullscreen');
      inFullscreen = false;
      return Promise.resolve();
    },
  });
  Object.defineProperty(document, 'fullscreenElement', {
    configurable: true,
    get: () => (inFullscreen ? document.documentElement : null),
  });
}

const refusedWith = (name: string) => (): Promise<void> => {
  const error = new Error('refused');
  error.name = name;
  return Promise.reject(error);
};

async function enter(controls: { current: ReturnType<typeof useKeyboardLock> }): Promise<void> {
  await act(async () => {
    controls.current.enter();
    await Promise.resolve();
  });
}

beforeEach(() => {
  calls = [];
  inFullscreen = false;
  lockResult = () => Promise.resolve();
  stubImmersiveApis();
});

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(navigator, 'keyboard');
  Reflect.deleteProperty(document.documentElement, 'requestFullscreen');
  Reflect.deleteProperty(document, 'exitFullscreen');
  Reflect.deleteProperty(document, 'fullscreenElement');
});

describe('useKeyboardLock', () => {
  it('locks the keyboard before asking for fullscreen', async () => {
    // The other order would be a liability if Chrome ever shipped the permission
    // prompt it announced: awaiting it would spend the activation fullscreen needs.
    const { result } = renderHook(useKeyboardLock);

    await enter(result);

    expect(calls).toEqual(['lock', 'requestFullscreen']);
    expect(result.current.active).toBe(true);
    expect(result.current.error).toBeNull();
  });

  it('releases the lock when fullscreen ends by any route', async () => {
    // Escape held down, the window chrome, another page — all of them land
    // here, and a lock left armed keeps eating Ctrl+W in the next tab.
    const { result } = renderHook(useKeyboardLock);
    await enter(result);
    calls.length = 0;
    inFullscreen = false;

    act(() => {
      fireEvent(document, new Event('fullscreenchange'));
    });

    expect(calls).toEqual(['unlock']);
    expect(result.current.active).toBe(false);
  });

  it('names the refusal when the browser turns keyboard capture down', async () => {
    lockResult = refusedWith('NotAllowedError');
    const { result } = renderHook(useKeyboardLock);

    await enter(result);

    expect(result.current.error).toBe('Your browser refused keyboard capture for this page.');
    expect(result.current.active).toBe(false);
    // Never left half-armed: the lock is released even though it never took.
    expect(calls).toEqual(['lock', 'unlock']);
  });

  it('releases the lock when the screen unmounts', async () => {
    const lock = renderHook(useKeyboardLock);
    await enter(lock.result);
    calls.length = 0;

    lock.unmount();

    expect(calls).toEqual(['unlock']);
  });

  it('reports itself unsupported where the API does not exist', () => {
    // Firefox and Safari ship no `navigator.keyboard`, and the toggle is not
    // rendered there at all.
    Reflect.deleteProperty(navigator, 'keyboard');
    const { result } = renderHook(useKeyboardLock);

    expect(result.current.supported).toBe(false);

    act(() => {
      result.current.enter();
    });

    expect(calls).toEqual([]);
  });
});

describe('useKeyboardLock across a view remount', () => {
  // The flag is module state, and these tests set it: leave full screen so the
  // next test starts outside immersive mode.
  afterEach(() => {
    inFullscreen = false;
    fireEvent(document, new Event('fullscreenchange'));
  });

  /** Enter immersive mode in one view, then unmount it as a session switch does. */
  async function enterThenUnmount(): Promise<void> {
    const first = renderHook(useKeyboardLock);
    await enter(first.result);
    first.unmount();
    calls.length = 0;
  }

  it('takes the lock again when the next view mounts while the page is still in full screen', async () => {
    // A session switch remounts the terminal view; the old one releases the
    // lock on unmount and full screen stays on. Without a new lock, Esc leaves
    // full screen instead of reaching the TUI.
    await enterThenUnmount();

    const next = renderHook(useKeyboardLock);
    await act(async () => {
      await Promise.resolve();
    });

    expect(calls).toEqual(['lock']);
    expect(next.result.current.active).toBe(true);
    // Full screen is already held: no second request for it.
    expect(calls).not.toContain('requestFullscreen');
  });

  it('does not resume after full screen ended while no view was mounted', async () => {
    // The page then enters full screen by another route (the chat's plain full
    // screen): that is not immersive mode, and the keys must stay the browser's.
    await enterThenUnmount();
    inFullscreen = false;
    fireEvent(document, new Event('fullscreenchange'));
    inFullscreen = true;

    const next = renderHook(useKeyboardLock);
    await act(async () => {
      await Promise.resolve();
    });

    expect(calls).toEqual([]);
    expect(next.result.current.active).toBe(false);
  });

  it('does not resume after the user left immersive mode with the toggle', async () => {
    const first = renderHook(useKeyboardLock);
    await enter(first.result);
    act(() => {
      first.result.current.exit();
    });
    first.unmount();
    // Whatever the browser did with the exit request, the user asked to leave.
    inFullscreen = true;
    calls.length = 0;

    const next = renderHook(useKeyboardLock);
    await act(async () => {
      await Promise.resolve();
    });

    expect(calls).toEqual([]);
    expect(next.result.current.active).toBe(false);
  });

  it('ignores the refusal of a lock its own cleanup superseded', async () => {
    // StrictMode mounts the effect twice. The second `lock()` rejects the
    // first one, which is still pending; that rejection belongs to a mount that
    // is already gone and must not end immersive mode for the live one.
    await enterThenUnmount();
    let refuseFirst = (): void => undefined;
    const pending = [
      () =>
        new Promise<void>((_resolve, reject) => {
          refuseFirst = () => {
            reject(new Error('superseded'));
          };
        }),
      () => Promise.resolve(),
    ];
    lockResult = () => (pending.shift() ?? (() => Promise.resolve()))();

    const next = renderHook(useKeyboardLock, { reactStrictMode: true });
    expect(calls).toEqual(['lock', 'unlock', 'lock']);
    await act(async () => {
      refuseFirst();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(next.result.current.active).toBe(true);

    // Immersive mode is still on: the view after this one locks again.
    next.unmount();
    calls.length = 0;
    renderHook(useKeyboardLock);
    expect(calls).toEqual(['lock']);
  });

  it('reports itself inactive when the browser refuses the new lock', async () => {
    await enterThenUnmount();
    lockResult = refusedWith('NotAllowedError');

    const next = renderHook(useKeyboardLock);
    await act(async () => {
      await Promise.resolve();
    });

    expect(next.result.current.active).toBe(false);

    // And the refusal ends immersive mode: the view after it does not try again.
    next.unmount();
    calls.length = 0;
    lockResult = () => Promise.resolve();
    renderHook(useKeyboardLock);

    expect(calls).toEqual([]);
  });
});
