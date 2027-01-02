import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigationType, useParams } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../test/localStorageStub';
import type { Agent } from '../../api/agentRepository';
import type { SessionResponse } from '../../protocol/dto/session';

const api = vi.hoisted(() => ({
  agents: [] as Agent[],
  sessions: [] as SessionResponse[],
  stops: [] as { sessionId: string; force: boolean }[],
  stopResult: (): Promise<void> => Promise.resolve(),
  /** Navigations and evictions in call order — the DOM probe lags a render behind. */
  trace: [] as string[],
}));

vi.mock('react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router')>();
  return {
    ...actual,
    useNavigate: () => {
      const navigate = actual.useNavigate();
      return ((to: unknown, options?: unknown) => {
        if (typeof to === 'string') api.trace.push(`navigate:${to}`);
        return (navigate as (to: unknown, options?: unknown) => unknown)(to, options);
      }) as ReturnType<typeof actual.useNavigate>;
    },
  };
});

vi.mock('../../api/agentRepository', () => ({
  listAgents: () => Promise.resolve(api.agents),
}));

// Only the agent on screen has sessions here; `SessionsPanelTree.test.tsx` covers
// several agents with lists of their own.
vi.mock('../../api/sessionRepository', () => ({
  listSessions: (agentId: string) => Promise.resolve(agentId === 'a1' ? api.sessions : []),
  stopSession: (_agentId: string, sessionId: string, force: boolean) => {
    api.stops.push({ sessionId, force });
    return api.stopResult();
  },
}));

vi.mock('../../api/workspaceRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/workspaceRepository')>()),
  listWorkspaces: () => Promise.resolve([]),
}));

// The computer keeps its own custom agent types.
vi.mock('../../api/agentCapabilities', async () => {
  const { agentVersionSchema } = await import('../../protocol/dto/agentVersion');
  const info = agentVersionSchema.parse({
    name: 'desktop',
    server_version: '1.0.0',
    protocol_versions: [9],
    min_client_version: 1,
    capabilities: { custom_agent_types: { local: true } },
  });
  return { fetchAgentCapabilities: () => Promise.resolve(info) };
});

vi.mock('../../api/customAgentTypeRepository', () => ({
  listAgentCustomAgentTypes: () =>
    Promise.resolve({
      types: [
        { id: 'ab12cd34ef56', name: 'Aider', command: 'aider', createdAt: 'c', updatedAt: 'u' },
      ],
    }),
}));

// Before any persisted store is imported.
stubLocalStorage();

const { sessionResponseSchema } = await import('../../protocol/dto/session');
const { useLastSessionStore } = await import('../../stores/lastSessionStore');
const { useSelectedAgentStore } = await import('../../stores/selectedAgentStore');
const { SessionsPanel } = await import('./SessionsPanel');
const { ApiError } = await import('../../api/errors');
const { useToastStore } = await import('../../stores/toastStore');
const { useStopHandOffStore } = await import('../../stores/stopHandOffStore');
const { queryKeys } = await import('../../lib/queryKeys');
const { setTerminalEvictor } = await import('../../terminal/terminalEviction');
// No socket is ever built here, so both halves of the synced signal are
// staged directly, the way `TerminalScreen.test.tsx` does.
const { markSessionsSynced, resetSessionsSynced } = await import(
  '../../realtime/__testing__/sessionsSynced'
);

const agent = (agentId: string, name: string, online: boolean): Agent => ({
  agentId,
  name,
  online,
  createdAt: '2026-08-04T10:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: null,
  supportsDeviceOrders: false,
  strictMode: false,
});

const session = (sessionId: string, over: Record<string, unknown> = {}): SessionResponse =>
  sessionResponseSchema.parse({
    session_id: sessionId,
    state: 'running',
    created_at: '2026-08-04T10:00:00Z',
    ...over,
  });

/** Where the router is and how it got there: a switch must `replace`. */
function Probe() {
  return (
    <>
      <span data-testid="location">{useLocation().pathname}</span>
      <span data-testid="navigation-type">{useNavigationType()}</span>
    </>
  );
}

const currentPath = (): string | null => screen.getByTestId('location').textContent;
const navigationType = (): string | null => screen.getByTestId('navigation-type').textContent;

const calls = {
  pinned: [] as boolean[],
  closes: 0,
};

function renderPanel({
  docked = false,
  pinned = false,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  handOff = null,
}: {
  docked?: boolean;
  pinned?: boolean;
  client?: QueryClient;
  handOff?: { departing: { session: SessionResponse; index: number } | null } | null;
} = {}) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/agents/a1/sessions/s1']}>
        <Probe />
        <SessionsPanel
          agentId="a1"
          sessionId="s1"
          docked={docked}
          pinned={pinned}
          onPinnedChange={(next) => {
            calls.pinned.push(next);
          }}
          onClose={() => {
            calls.closes += 1;
          }}
          handOff={handOff}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.agents = [agent('a1', 'desktop', true)];
  api.sessions = [];
  api.stops = [];
  api.trace = [];
  api.stopResult = () => Promise.resolve();
  calls.pinned.length = 0;
  calls.closes = 0;
});

afterEach(() => {
  cleanup();
  resetSessionsSynced();
  useLastSessionStore.setState({ lastUsedSessionIds: {} });
  useSelectedAgentStore.setState({ selectedAgentId: null });
  useToastStore.setState({ toasts: [] });
  useStopHandOffStore.setState({ handOff: null });
  setTerminalEvictor(null);
});

describe('SessionsPanel rows', () => {
  it('reads as reconnecting until the list is agent-authoritative', () => {
    // A cached list from a dropped tunnel still has rows in it; showing them as
    // switchable would attach to sessions the agent may no longer have.
    api.sessions = [session('s1')];
    renderPanel();

    expect(screen.getByText('Reconnecting…')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Sessions in Other folders' })).toBeNull();
  });

  it('lists the synced sessions with the current one marked, plus kind, workspace and attention', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s1', { title: 'fix: login', project_name: 'app', attention: 'awaiting_permission' }),
      session('s2', { kind: 'custom_ab12cd34ef56', project_name: 'api' }),
    ];
    renderPanel();

    // Each row sits under the workspace it names; the group carries the
    // workspace, so the subtitle is the kind label only.
    const appList = await screen.findByRole('list', { name: 'Sessions in app' });
    const current = within(appList).getByRole('button', { name: /fix: login/ });
    expect(current).toHaveAttribute('aria-current', 'true');
    expect(within(current).getByText('Claude Code')).toBeInTheDocument();
    expect(within(current).getByText('Needs permission')).toBeInTheDocument();

    // No title yet: the composite headline, the custom kind resolved through
    // the live registry, and no chip for a session that needs nothing.
    const apiList = screen.getByRole('list', { name: 'Sessions in api' });
    const other = await within(apiList).findByRole('button', { name: /Aider/ });
    expect(other).not.toHaveAttribute('aria-current');
    expect(within(other).queryByText(/Needs permission|Ready|Ended/)).toBeNull();
  });

  it('swaps the status square of a working row for the spinner and its chip for Working', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s1', { title: 'busy', activity: 'working', attention: 'turn_finished' }),
      session('s2', { title: 'between turns', activity: 'idle', attention: 'turn_finished' }),
    ];
    renderPanel();

    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });
    const busy = within(list).getByRole('button', { name: /busy/ });
    expect(within(busy).getByText('Working')).toBeInTheDocument();
    expect(within(busy).queryByText('Ready')).toBeNull();
    expect(busy.querySelector('.session-spinner')).not.toBeNull();
    expect(busy.querySelector('.session-dot')).toBeNull();

    const idle = within(list).getByRole('button', { name: /between turns/ });
    expect(within(idle).getByText('Ready')).toBeInTheDocument();
    expect(idle.querySelector('.session-spinner')).toBeNull();
    expect(idle.querySelector('.session-dot-running')).not.toBeNull();
  });

  it('says so when the agent has no sessions, and still offers to create one', async () => {
    markSessionsSynced('a1');
    renderPanel();

    expect(await screen.findByText('No active sessions')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'New session on desktop' })).toHaveAttribute(
      'href',
      '/agents/a1/new-session',
    );
  });

  it('switches by replacing the route and remembers the pick for auto-resume', async () => {
    // Replace, never push: Back from the new terminal must still return to
    // wherever this one was opened from, as on both mobile clients.
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' }), session('s2', { title: 'two' })];
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: /two/ }));

    expect(currentPath()).toBe('/agents/a1/sessions/s2');
    expect(navigationType()).toBe('REPLACE');
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a1: 's2' });
    expect(calls.closes).toBe(0);
  });

  it('closes rather than re-opening the session already on screen', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' })];
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: /one/ }));

    expect(currentPath()).toBe('/agents/a1/sessions/s1');
    expect(calls.closes).toBe(1);
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({});
  });
});

describe('SessionsPanel agents', () => {
  it('lists every agent as a node, an offline other one as a disabled header', async () => {
    api.agents = [agent('a1', 'desktop', true), agent('a2', 'laptop', false), agent('a3', 'server', true)];
    renderPanel();

    const tree = screen.getByRole('list', { name: 'Agents' });
    expect(await within(tree).findByRole('button', { name: /desktop/ })).toBeEnabled();
    expect(within(tree).getByRole('button', { name: /laptop/ })).toBeDisabled();
    expect(within(tree).getByRole('button', { name: /laptop/ })).toHaveTextContent('Offline');
    expect(within(tree).getByRole('button', { name: /server/ })).toBeEnabled();
    expect(screen.queryByRole('list', { name: 'Other agents' })).toBeNull();
  });

  it('only folds an online agent header: no navigation, no selected agent change', async () => {
    api.agents = [agent('a1', 'desktop', true), agent('a3', 'server', true)];
    renderPanel();
    const tree = screen.getByRole('list', { name: 'Agents' });

    fireEvent.click(await within(tree).findByRole('button', { name: /server/ }));

    expect(useSelectedAgentStore.getState().selectedAgentId).toBeNull();
    expect(currentPath()).toBe('/agents/a1/sessions/s1');
  });

  it('reports the connected agent offline when the list says so', async () => {
    api.agents = [agent('a1', 'desktop', false)];
    renderPanel();

    await screen.findByText('desktop');
    expect(screen.getByText('Offline')).toBeInTheDocument();
  });
});

describe('SessionsPanel stop', () => {
  const toastMessages = () => useToastStore.getState().toasts.map((t) => [t.message, t.kind]);
  const rowItem = (list: HTMLElement, title: string): HTMLElement => {
    const item = within(list).getByRole('button', { name: new RegExp(title) }).closest('li');
    if (item === null) throw new Error(`no list item for ${title}`);
    return item;
  };

  it('offers Stop only on running and starting rows', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s1', { title: 'one' }),
      session('s2', { title: 'two', state: 'starting' }),
      session('s3', { title: 'three', state: 'stopped' }),
    ];
    renderPanel();

    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });
    expect(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' })).toBeEnabled();
    expect(within(rowItem(list, 'two')).getByRole('button', { name: 'Stop session' })).toBeEnabled();
    expect(within(rowItem(list, 'three')).queryByRole('button', { name: 'Stop session' })).toBeNull();
  });

  it('stops another session with the chosen force flag and stays on this terminal', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' }), session('s2', { title: 'two' })];
    useLastSessionStore.setState({ lastUsedSessionIds: { a1: 's1' } });
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'two')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Force Stop' }));

    await waitFor(() => {
      expect(toastMessages()).toEqual([['Session stopped.', 'success']]);
    });
    expect(api.stops).toEqual([{ sessionId: 's2', force: true }]);
    expect(currentPath()).toBe('/agents/a1/sessions/s1');
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(calls.closes).toBe(0);
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a1: 's1' });
  });

  it('leaves for the sessions list before evicting the terminal it stopped', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' })];
    useLastSessionStore.setState({ lastUsedSessionIds: { a1: 's1', a2: 's9' } });
    setTerminalEvictor((_agentId, ids) => {
      api.trace.push(`evict:${ids.join(',')}`);
    });
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/');
    });
    expect(navigationType()).toBe('REPLACE');
    expect(api.stops).toEqual([{ sessionId: 's1', force: false }]);
    // Evicting first would tear the live view down under the user.
    expect(api.trace).toEqual(['navigate:/', 'evict:s1']);
    expect(toastMessages()).toEqual([['Session stopped.', 'success']]);
    // Otherwise an unclaimed auto-resume sends the list straight back into it.
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a2: 's9' });
  });

  it('moves to the nearest open session below instead of the list, before evicting', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s0', { title: 'zero' }),
      session('s1', { title: 'one' }),
      session('s2', { title: 'two' }),
    ];
    useLastSessionStore.setState({ lastUsedSessionIds: { a1: 's1', a2: 's9' } });
    setTerminalEvictor((_agentId, ids) => {
      api.trace.push(`evict:${ids.join(',')}`);
    });
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/a1/sessions/s2');
    });
    expect(navigationType()).toBe('REPLACE');
    expect(api.trace).toEqual(['navigate:/agents/a1/sessions/s2', 'evict:s1']);
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a1: 's2', a2: 's9' });
    expect(toastMessages()).toEqual([['Session stopped.', 'success']]);
  });

  it('hands the next terminal the stopped row and the open overlay', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s0', { title: 'zero' }),
      session('s1', { title: 'one' }),
      session('s2', { title: 'two' }),
    ];
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/a1/sessions/s2');
    });
    expect(useStopHandOffStore.getState().handOff).toEqual({
      agentId: 'a1',
      sessionId: 's2',
      departing: { session: session('s1', { title: 'one' }), index: 1 },
      overlayOpen: true,
    });
  });

  it('does not ask a docked rail to reopen as an overlay', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' }), session('s2', { title: 'two' })];
    renderPanel({ docked: true, pinned: true });
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/a1/sessions/s2');
    });
    expect(useStopHandOffStore.getState().handOff?.overlayOpen).toBe(false);
  });

  it('keeps another stopped row on screen as a leaving, inert item after the push drops it', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s1', { title: 'one' }),
      session('s2', { title: 'two' }),
      session('s3', { title: 'three' }),
    ];
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderPanel({ client });
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'two')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    await waitFor(() => {
      expect(toastMessages()).toEqual([['Session stopped.', 'success']]);
    });
    client.setQueryData(queryKeys.sessions('a1'), [
      session('s1', { title: 'one' }),
      session('s3', { title: 'three' }),
    ]);

    await waitFor(() => {
      expect(list.querySelectorAll('li')).toHaveLength(3);
    });
    const items = [...list.querySelectorAll('li')];
    expect(items[1]).toHaveClass('sessions-panel-item-leaving');
    expect(items[1]).toHaveAttribute('aria-hidden', 'true');
    expect(items[1]).toHaveAttribute('inert');
    // Hidden from the accessibility tree: only the live rows are buttons.
    expect(within(list).queryByRole('button', { name: /two/ })).toBeNull();
    expect(items[0]).not.toHaveClass('sessions-panel-item-leaving');
  });

  it('opens on a hand-off with the stopped row leaving at its old place and the new row settling', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s0', { title: 'zero' }), session('s1', { title: 'one' })];
    renderPanel({
      handOff: { departing: { session: session('sx', { title: 'gone' }), index: 1 } },
    });
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    const items = [...list.querySelectorAll('li')];
    expect(items).toHaveLength(3);
    expect(items[1]).toHaveClass('sessions-panel-item-leaving');
    expect(rowItem(list, 'one')).toHaveClass(
      'sessions-panel-item-current',
      'sessions-panel-item-arriving',
    );
    expect(rowItem(list, 'zero')).not.toHaveClass('sessions-panel-item-arriving');
  });

  it('picks by the list as confirmed even when the stopped row is pushed away mid-stop', async () => {
    markSessionsSynced('a1');
    api.sessions = [
      session('s0', { title: 'zero' }),
      session('s1', { title: 'one' }),
      session('s2', { title: 'two' }),
      session('s3', { title: 'three' }),
    ];
    let resolveStop = () => {};
    api.stopResult = () =>
      new Promise<void>((resolve) => {
        resolveStop = resolve;
      });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderPanel({ client });
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    await waitFor(() => {
      expect(api.stops).toEqual([{ sessionId: 's1', force: false }]);
    });
    // The agent's push lands first: the stopped row is gone and its old
    // neighbour below has ended, so only the snapshot still knows the order.
    client.setQueryData(queryKeys.sessions('a1'), [
      session('s0', { title: 'zero' }),
      session('s2', { title: 'two', state: 'stopped' }),
      session('s3', { title: 'three' }),
    ]);
    await waitFor(() => {
      expect(within(list).queryByRole('button', { name: /one/ })).toBeNull();
    });
    resolveStop();

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/a1/sessions/s0');
    });
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a1: 's0' });
  });

  it('treats a 404 on the current session as already stopped and still leaves', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' })];
    api.stopResult = () =>
      Promise.reject(
        new ApiError({ status: 404, message: 'Not found', code: null, retryAfterSeconds: null, detail: null }),
      );
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/');
    });
    expect(toastMessages()).toEqual([['Session stopped.', 'success']]);
  });

  it('reports a failed stop and stays put', async () => {
    markSessionsSynced('a1');
    api.sessions = [session('s1', { title: 'one' })];
    api.stopResult = () =>
      Promise.reject(
        new ApiError({ status: 500, message: 'boom', code: null, retryAfterSeconds: null, detail: null }),
      );
    renderPanel();
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });

    fireEvent.click(within(rowItem(list, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(toastMessages()).toEqual([['Failed to stop session: boom', 'error']]);
    });
    expect(currentPath()).toBe('/agents/a1/sessions/s1');
    expect(screen.queryByRole('alertdialog')).toBeNull();
  });
});

describe('SessionsPanel scroll', () => {
  // jsdom has no layout and ignores `scrollTop` writes. Each list box keeps
  // its own value here, so a panel that mounts later starts at 0, as a real
  // one does. The reveal records where its list stood when it ran.
  const scrollTops = new WeakMap<Element, number>();
  const reveals: { title: string | null | undefined; listTop: number }[] = [];
  const nativeScrollIntoView = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView');

  beforeEach(() => {
    Object.defineProperty(HTMLDivElement.prototype, 'scrollTop', {
      configurable: true,
      get(this: HTMLDivElement) {
        return scrollTops.get(this) ?? 0;
      },
      set(this: HTMLDivElement, value: number) {
        scrollTops.set(this, value);
      },
    });
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element) {
      reveals.push({
        title: this.querySelector('.session-title')?.textContent,
        listTop: this.closest('.sessions-panel-scroll')?.scrollTop ?? -1,
      });
    };
  });

  afterEach(() => {
    Reflect.deleteProperty(HTMLDivElement.prototype, 'scrollTop');
    if (nativeScrollIntoView !== undefined) {
      Object.defineProperty(Element.prototype, 'scrollIntoView', nativeScrollIntoView);
    }
    reveals.length = 0;
  });

  /** Each session screen mounts a panel of its own, as `TerminalScreen` keys its view. */
  function SessionScreen() {
    const { sessionId = '' } = useParams();
    return (
      <SessionsPanel
        key={sessionId}
        agentId="a1"
        sessionId={sessionId}
        docked
        pinned
        onPinnedChange={() => undefined}
        onClose={() => {
          calls.closes += 1;
        }}
      />
    );
  }

  it('keeps the docked list where it was scrolled when a switch mounts the next panel', async () => {
    markSessionsSynced('a1');
    api.sessions = Array.from({ length: 12 }, (_, i) =>
      session(`s${String(i + 1)}`, { title: `row ${String(i + 1)}` }),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={['/agents/a1/sessions/s10']}>
          <Probe />
          <Routes>
            <Route path="/agents/:agentId/sessions/:sessionId" element={<SessionScreen />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const list = await screen.findByRole('list', { name: 'Sessions in Other folders' });
    const scroller = list.closest<HTMLElement>('.sessions-panel-scroll');
    if (scroller === null) throw new Error('no scroll box');
    scroller.scrollTop = 500;
    fireEvent.scroll(scroller);
    reveals.length = 0;

    fireEvent.click(within(list).getByRole('button', { name: /row 11/ }));

    expect(currentPath()).toBe('/agents/a1/sessions/s11');
    // The position comes back before the new row is brought into view, so
    // `block: 'nearest'` only nudges a row the old position hides.
    await waitFor(() => {
      expect(reveals).toEqual([{ title: 'row 11', listTop: 500 }]);
    });
    const next = screen
      .getByRole('list', { name: 'Sessions in Other folders' })
      .closest('.sessions-panel-scroll');
    expect(next).not.toBe(scroller);
    expect(next?.scrollTop).toBe(500);
  });
});
