import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { PreviewGrant, PreviewLaunchResponse } from '../../protocol/dto/previews';
import { usePreviewOpener } from './usePreviewOpener';

/** The agent's and the relay's answers, and the order things happened in. */
const calls = vi.hoisted(
  (): {
    log: string[];
    create: () => Promise<PreviewGrant>;
    launch: () => Promise<PreviewLaunchResponse>;
  } => ({
    log: [],
    create: () => Promise.reject(new Error('set by each test')),
    launch: () => Promise.reject(new Error('set by each test')),
  }),
);

vi.mock('../../api/previewRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/previewRepository')>()),
  createPreview: (agentId: string, port: number, sessionId: string | null) => {
    calls.log.push(`create ${agentId} ${String(port)} ${String(sessionId)}`);
    return calls.create();
  },
  launchPreview: (agentId: string, grantId: string, path: string | null) => {
    calls.log.push(`launch ${agentId} ${grantId} ${String(path)}`);
    return calls.launch();
  },
}));

const GRANT: PreviewGrant = {
  id: 'g1',
  port: 5173,
  session_id: 's1',
  created_at: '2026-12-15T10:00:00Z',
  last_used_at: undefined,
  expires_at: '2026-12-16T10:00:00Z',
};
const LAUNCH_URL = 'https://p-abc.preview.example/launch?t=one-time';

/** The new tab, as far as the opener touches it. */
function fakeTab() {
  const tab = {
    opener: window as unknown,
    closed: false,
    document: { title: '', body: { textContent: '' } },
    location: { replace: (url: string) => void calls.log.push(`navigate ${url}`) },
    close: () => {
      calls.log.push('close');
      tab.closed = true;
    },
  };
  return tab;
}

let tab: ReturnType<typeof fakeTab> | null;

beforeEach(() => {
  calls.log = [];
  tab = fakeTab();
  vi.spyOn(window, 'open').mockImplementation((url) => {
    calls.log.push(`open ${String(url)}`);
    return tab as unknown as Window;
  });
  calls.create = () => Promise.resolve(GRANT);
  calls.launch = () => Promise.resolve({ url: LAUNCH_URL, expires_in: 60 });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const opener = () => renderHook(() => usePreviewOpener('a1', 's1'));
const settle = () =>
  act(async () => {
    await Promise.resolve();
  });

describe('usePreviewOpener', () => {
  it('opens the tab inside the click, cuts its opener, and loads the launch link once both calls answer', async () => {
    let grantMade: (grant: PreviewGrant) => void = () => undefined;
    calls.create = () =>
      new Promise<PreviewGrant>((resolve) => {
        grantMade = resolve;
      });
    const consoleLines: unknown[][] = [];
    for (const method of ['log', 'info', 'warn', 'error', 'debug'] as const) {
      vi.spyOn(console, method).mockImplementation((...args: unknown[]) => {
        consoleLines.push(args);
      });
    }
    const { result } = opener();

    act(() => {
      result.current.open(5173, '/path?x=1');
    });

    // A tab opened after an `await` is blocked: it must open before any answer.
    expect(calls.log).toEqual(['open about:blank', 'create a1 5173 s1']);
    expect(tab?.opener).toBeNull();
    expect(result.current.state).toEqual({ status: 'opening', port: 5173 });

    grantMade(GRANT);
    await settle();

    expect(calls.log).toEqual([
      'open about:blank',
      'create a1 5173 s1',
      'launch a1 g1 /path?x=1',
      `navigate ${LAUNCH_URL}`,
    ]);
    expect(result.current.state).toEqual({ status: 'opened', port: 5173 });
    // The one-time link is never logged.
    expect(JSON.stringify(consoleLines)).not.toContain('one-time');
  });

  it('closes the tab and reports the failure when a call fails', async () => {
    calls.launch = () => Promise.reject(new TypeError('Failed to fetch'));
    const { result } = opener();

    act(() => {
      result.current.open(5173, null);
    });
    await settle();

    expect(calls.log).toEqual(['open about:blank', 'create a1 5173 s1', 'launch a1 g1 null', 'close']);
    expect(result.current.state.status).toBe('error');
  });

  it.each([
    ['a script link', 'javascript:alert(1)'],
    ['a data link', 'data:text/html,<script>alert(1)</script>'],
    ["this app's own origin", `${window.location.origin}/agents`],
    ['no link at all', 'not a link'],
  ])('never loads %s into the tab', async (_label, url) => {
    // The tab is this app's about:blank: anything but a preview host would run as the app.
    calls.launch = () => Promise.resolve({ url, expires_in: 60 });
    const { result } = opener();

    act(() => {
      result.current.open(5173, null);
    });
    await settle();

    expect(calls.log).toEqual(['open about:blank', 'create a1 5173 s1', 'launch a1 g1 null', 'close']);
    expect(result.current.state.status).toBe('error');
  });

  it.each([
    [
      'the browser blocked the tab',
      () => {
        tab = null;
      },
    ],
    [
      'the user closed the tab',
      () => {
        if (tab !== null) tab.closed = true;
      },
    ],
  ])('offers the launch link to click when %s', async (_label, loseTheTab) => {
    loseTheTab();
    const { result } = opener();

    act(() => {
      result.current.open(5173, null);
    });
    await settle();

    expect(calls.log).not.toContain(`navigate ${LAUNCH_URL}`);
    expect(result.current.state).toEqual({ status: 'blocked', url: LAUNCH_URL });
  });
});
