import { onlineManager } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import { RouterProvider, createMemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubWebStorage } from '../test/localStorageStub';
import { RouteError } from './RouteError';

const reload = vi.fn();

/** What Vite's import helper does with a chunk that did not load: report it, then throw it. */
function failChunk(): never {
  const error = new TypeError('Failed to fetch dynamically imported module');
  window.dispatchEvent(Object.assign(new Event('vite:preloadError'), { payload: error }));
  throw error;
}

/** Opens a lazy route, as a tab does with a session. */
function openRoute(lazy: () => never = failChunk): void {
  cleanup();
  const router = createMemoryRouter([
    {
      path: '/',
      errorElement: <RouteError />,
      hydrateFallbackElement: <p>starting</p>,
      children: [{ index: true, lazy: () => Promise.resolve().then(lazy) }],
    },
  ]);
  render(<RouterProvider router={router} />);
}

const errorScreen = () => screen.findByRole('heading', { name: 'Something went wrong' });

beforeEach(() => {
  stubWebStorage('sessionStorage');
  vi.stubGlobal('location', { reload });
  vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-08-01T10:00:00Z') });
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
});

afterEach(() => {
  cleanup();
  reload.mockReset();
  onlineManager.setOnline(true);
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('RouteError', () => {
  it('reloads for a chunk that did not load, at most once a minute', async () => {
    openRoute();
    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(1);
    });
    expect(screen.getByRole('status')).toHaveTextContent('Loading');

    vi.setSystemTime(Date.now() + 59_000);
    openRoute();
    await errorScreen();
    expect(reload).toHaveBeenCalledTimes(1);

    vi.setSystemTime(Date.now() + 1_000);
    openRoute();
    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(2);
    });
  });

  it.each([
    {
      name: 'the browser is offline',
      arrange: () => {
        vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
      },
    },
    {
      name: 'the relay does not answer',
      arrange: () => {
        onlineManager.setOnline(false);
      },
    },
    {
      name: 'storage throws, so nothing would hold the limit',
      arrange: () => {
        vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => {
          throw new DOMException('denied', 'SecurityError');
        });
      },
    },
  ])('shows the error screen and does not reload when $name', async ({ arrange }) => {
    arrange();

    openRoute();

    await errorScreen();
    expect(reload).not.toHaveBeenCalled();
  });

  it('does not reload for an error that no chunk caused', async () => {
    openRoute(() => {
      throw new TypeError('x is undefined');
    });

    await errorScreen();
    expect(reload).not.toHaveBeenCalled();
  });
});
