/**
 * The panel as a tree: every agent of the account, each online one with its
 * own sessions under its workspaces. `SessionsPanel.test.tsx` covers the rows
 * and the stop flow of the agent on screen.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation, useNavigationType } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../test/localStorageStub';
import type { Agent } from '../../api/agentRepository';
import type { WorkspaceInfo } from '../../api/workspaceRepository';
import type { SessionResponse } from '../../protocol/dto/session';

const api = vi.hoisted(
  (): {
    agents: Agent[];
    /** Each agent's own lists, as its tunnel would answer them. */
    sessions: Record<string, SessionResponse[]>;
    workspaces: Record<string, WorkspaceInfo[]>;
  } => ({ agents: [], sessions: {}, workspaces: {} }),
);

vi.mock('../../api/agentRepository', () => ({
  listAgents: () => Promise.resolve(api.agents),
}));

vi.mock('../../api/sessionRepository', () => ({
  listSessions: (agentId: string) => Promise.resolve(api.sessions[agentId] ?? []),
  stopSession: () => Promise.resolve(),
}));

vi.mock('../../api/workspaceRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/workspaceRepository')>()),
  listWorkspaces: (agentId: string) => Promise.resolve(api.workspaces[agentId] ?? []),
}));

vi.mock('../../api/customAgentTypeRepository', () => ({
  listCustomAgentTypes: () => Promise.resolve([]),
}));

// Before any persisted store is imported.
stubLocalStorage();

const { sessionResponseSchema } = await import('../../protocol/dto/session');
const { workspaceInfoSchema } = await import('../../protocol/dto/workspaces');
const { useLastSessionStore } = await import('../../stores/lastSessionStore');
const { useSelectedAgentStore } = await import('../../stores/selectedAgentStore');
const { useSessionsPanelStore } = await import('../../stores/sessionsPanelStore');
const { useStopHandOffStore } = await import('../../stores/stopHandOffStore');
const { useToastStore } = await import('../../stores/toastStore');
const { setTerminalEvictor } = await import('../../terminal/terminalEviction');
const { claimAutoResumeAttempt, resetAutoResumeAttempts } = await import(
  '../sessions/autoResume'
);
const { SessionsPanel } = await import('./SessionsPanel');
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
  supportsUninstall: false,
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

const workspace = (name: string, path: string): WorkspaceInfo =>
  workspaceInfoSchema.parse({ name, path });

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

let closes = 0;

/** The terminal of session `s1` on agent `a1`, with its panel open. */
function renderPanel() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/agents/a1/sessions/s1']}>
        <Probe />
        <SessionsPanel
          agentId="a1"
          sessionId="s1"
          docked={false}
          pinned={false}
          onPinnedChange={() => undefined}
          onClose={() => {
            closes += 1;
          }}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** Two online agents with workspaces and sessions, and one offline. */
function stageAccount() {
  api.agents = [
    agent('a1', 'desktop', true),
    agent('a3', 'server', true),
    agent('a2', 'laptop', false),
  ];
  api.workspaces = {
    a1: [
      workspace('app', '/home/me/app'),
      workspace('docs', '/home/me/docs'),
      workspace('api', '/home/me/api'),
    ],
    a3: [workspace('web', '/srv/web')],
  };
  api.sessions = {
    a1: [
      session('s1', { title: 'one', project_name: 'app' }),
      session('s2', { title: 'two', cwd: '/tmp/scratch' }),
      session('s3', { title: 'three', cwd: '/home/me/api/src' }),
      session('s4', { title: 'four', project_name: 'legacy' }),
    ],
    a3: [session('s9', { title: 'nine', project_name: 'web' })],
  };
  markSessionsSynced('a1');
  markSessionsSynced('a3');
}

/**
 * Both agents' sessions and workspaces have arrived: a workspace's link needs
 * both lists. A label query, since role queries over the whole tree are slow
 * enough to outlast a `findBy` on a busy runner.
 */
async function treeLoaded() {
  await screen.findByLabelText('New session in app');
  await screen.findByLabelText('New session in web');
}

/** Each session list under an agent, as `[label, row titles]`. */
const groupsOf = (agentTree: HTMLElement) =>
  within(agentTree)
    .getAllByRole('list', { name: /^Sessions in / })
    .map((list) => [
      list.getAttribute('aria-label'),
      [...list.querySelectorAll('.session-title')].map((title) => title.textContent),
    ]);

const linksOf = (name: RegExp) =>
  screen
    .getAllByRole('link', { name })
    .map((link) => [link.getAttribute('aria-label'), link.getAttribute('href')]);

const rowItem = (list: HTMLElement, title: string): HTMLElement => {
  const item = within(list).getByRole('button', { name: new RegExp(title) }).closest('li');
  if (item === null) throw new Error(`no list item for ${title}`);
  return item;
};

beforeEach(() => {
  api.agents = [];
  api.sessions = {};
  api.workspaces = {};
  closes = 0;
});

afterEach(() => {
  cleanup();
  resetSessionsSynced();
  useLastSessionStore.setState({ lastUsedSessionIds: {} });
  useSelectedAgentStore.setState({ selectedAgentId: null });
  useSessionsPanelStore.setState({ collapsed: [] });
  useToastStore.setState({ toasts: [] });
  useStopHandOffStore.setState({ handOff: null });
  setTerminalEvictor(null);
  resetAutoResumeAttempts();
});

describe('SessionsPanel tree', () => {
  it("groups each online agent's own sessions by workspace, and shows an offline agent as a header", async () => {
    stageAccount();
    renderPanel();
    await treeLoaded();

    const desktop = screen.getByRole('list', { name: 'Workspaces on desktop' });
    // `three` ran in a typed folder inside `api`; `legacy` is a workspace
    // only its session still names; `two` ran outside every workspace.
    expect(groupsOf(desktop)).toEqual([
      ['Sessions in app', ['one']],
      ['Sessions in api', ['three']],
      ['Sessions in legacy', ['four']],
      ['Sessions in Other folders', ['two']],
    ]);
    const server = screen.getByRole('list', { name: 'Workspaces on server' });
    expect(groupsOf(server)).toEqual([['Sessions in web', ['nine']]]);

    const laptop = screen.getByRole('button', { name: /laptop/ });
    expect(laptop).toBeDisabled();
    expect(laptop).toHaveTextContent('Offline');
    expect(screen.queryByRole('list', { name: 'Workspaces on laptop' })).toBeNull();
  });

  it('offers a new session in each workspace the agent still has, and on each online agent', async () => {
    stageAccount();
    renderPanel();
    await treeLoaded();

    // Not in `legacy` or the other folders, which the wizard cannot start in,
    // and nothing on the offline laptop. `docs` has no session, so it waits
    // under the folded "Other workspaces" until the user opens it.
    expect(linksOf(/^New session in /)).toEqual([
      ['New session in app', '/agents/a1/new-session?step=mode&workspace=app'],
      ['New session in api', '/agents/a1/new-session?step=mode&workspace=api'],
      ['New session in web', '/agents/a3/new-session?step=mode&workspace=web'],
    ]);

    fireEvent.click(screen.getByRole('button', { name: /Other workspaces/, expanded: false }));

    expect(linksOf(/^New session in /)).toEqual([
      ['New session in app', '/agents/a1/new-session?step=mode&workspace=app'],
      ['New session in api', '/agents/a1/new-session?step=mode&workspace=api'],
      ['New session in docs', '/agents/a1/new-session?step=mode&workspace=docs'],
      ['New session in web', '/agents/a3/new-session?step=mode&workspace=web'],
    ]);
    // The one fold that starts closed: listed means the user opened it.
    expect(useSessionsPanelStore.getState().collapsed).toEqual(['a1/idle']);
    expect(linksOf(/^New session on /)).toEqual([
      ['New session on desktop', '/agents/a1/new-session'],
      ['New session on server', '/agents/a3/new-session'],
    ]);
  });

  it("opens another agent's session in place, remembered and selected for that agent", async () => {
    stageAccount();
    useLastSessionStore.setState({ lastUsedSessionIds: { a1: 's1' } });
    useSelectedAgentStore.setState({ selectedAgentId: 'a1' });
    renderPanel();
    await treeLoaded();
    const web = screen.getByRole('list', { name: 'Sessions in web' });

    fireEvent.click(within(web).getByRole('button', { name: /nine/ }));

    expect(currentPath()).toBe('/agents/a3/sessions/s9');
    expect(navigationType()).toBe('REPLACE');
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a1: 's1', a3: 's9' });
    expect(useSelectedAgentStore.getState().selectedAgentId).toBe('a3');
    expect(closes).toBe(0);
  });

  it.each([
    ['opens one of its sessions', () => screen.getByRole('button', { name: /nine/ })],
    ['starts a session in one of its workspaces', () => screen.getByLabelText('New session in web')],
  ])(
    'selects another agent and spends its auto-resume when the panel %s',
    async (_, target) => {
      // Back to the list shows the agent the user just left, and its one
      // auto-resume must not bounce them into the session they came from.
      stageAccount();
      useSelectedAgentStore.setState({ selectedAgentId: 'a1' });
      renderPanel();
      await treeLoaded();

      fireEvent.click(target());

      expect(useSelectedAgentStore.getState().selectedAgentId).toBe('a3');
      expect(claimAutoResumeAttempt('a3')).toBe(false);
    },
  );

  it.each([
    ['its nearest open session', ['one', 'two'], '/agents/a1/sessions/s2'],
    ['the list', ['one'], '/'],
  ])(
    'selects the agent and spends its auto-resume when its session on screen stops and leaves for %s',
    async (_, titles, landing) => {
      api.agents = [agent('a1', 'desktop', true), agent('a2', 'laptop', false)];
      api.workspaces = { a1: [workspace('app', '/home/me/app')] };
      api.sessions = {
        a1: titles.map((title, i) => session(`s${i + 1}`, { title, project_name: 'app' })),
      };
      // The list last showed the laptop; the terminal was opened some other way.
      useSelectedAgentStore.setState({ selectedAgentId: 'a2' });
      markSessionsSynced('a1');
      renderPanel();
      await screen.findByLabelText('New session in app');
      const app = screen.getByRole('list', { name: 'Sessions in app' });

      fireEvent.click(within(rowItem(app, 'one')).getByRole('button', { name: 'Stop session' }));
      fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

      await waitFor(() => {
        expect(currentPath()).toBe(landing);
      });
      // Back to the list shows the desktop, whose auto-resume must not send
      // the user back into the session they just left.
      expect(useSelectedAgentStore.getState().selectedAgentId).toBe('a1');
      expect(claimAutoResumeAttempt('a1')).toBe(false);
    },
  );

  it('hands a stopped session on screen to its nearest neighbour in the tree, not in the list', async () => {
    api.agents = [agent('a1', 'desktop', true)];
    api.workspaces = { a1: [workspace('front', '/w/front'), workspace('back', '/w/back')] };
    // The panel shows `two` first, under `front`, then `one` and `three`.
    api.sessions = {
      a1: [
        session('s1', { title: 'one', project_name: 'back' }),
        session('s2', { title: 'two', project_name: 'front' }),
        session('s3', { title: 'three', project_name: 'back' }),
      ],
    };
    markSessionsSynced('a1');
    renderPanel();
    await screen.findByLabelText('New session in back');
    const back = screen.getByRole('list', { name: 'Sessions in back' });

    fireEvent.click(within(rowItem(back, 'one')).getByRole('button', { name: 'Stop session' }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/a1/sessions/s3');
    });
    expect(navigationType()).toBe('REPLACE');
    // The fading row keeps its place in the agent's own order.
    expect(useStopHandOffStore.getState().handOff).toEqual({
      agentId: 'a1',
      sessionId: 's3',
      departing: { session: session('s1', { title: 'one', project_name: 'back' }), index: 0 },
      overlayOpen: true,
    });
    expect(useLastSessionStore.getState().lastUsedSessionIds).toEqual({ a1: 's3' });
  });

  it('restores a folded workspace and folds an agent, both kept for the next visit', async () => {
    api.agents = [agent('a1', 'desktop', true)];
    api.workspaces = { a1: [workspace('app', '/home/me/app'), workspace('api', '/home/me/api')] };
    api.sessions = {
      a1: [
        session('s1', { title: 'one', project_name: 'app' }),
        session('s2', { title: 'two', project_name: 'api' }),
      ],
    };
    useSessionsPanelStore.setState({ collapsed: ['a1/w:api'] });
    markSessionsSynced('a1');
    renderPanel();
    await screen.findByLabelText('New session in app');

    expect(screen.getByRole('list', { name: 'Sessions in app' })).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Sessions in api' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /^api/, expanded: false }));

    expect(await screen.findByRole('list', { name: 'Sessions in api' })).toBeInTheDocument();
    expect(useSessionsPanelStore.getState().collapsed).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: /desktop/, expanded: true }));

    expect(screen.queryByRole('list', { name: 'Workspaces on desktop' })).toBeNull();
    expect(useSessionsPanelStore.getState().collapsed).toEqual(['a1']);
  });

  it('opens the folds that hide the session on screen once, and keeps a fold made after', async () => {
    api.agents = [agent('a1', 'desktop', true)];
    api.workspaces = { a1: [workspace('app', '/home/me/app'), workspace('api', '/home/me/api')] };
    api.sessions = {
      a1: [
        session('s1', { title: 'one', project_name: 'app' }),
        session('s2', { title: 'two', project_name: 'api' }),
      ],
    };
    // Folded on an earlier visit, with `one` inside: the agent and `app`.
    useSessionsPanelStore.setState({ collapsed: ['a1', 'a1/w:app', 'a1/w:api'] });
    markSessionsSynced('a1');
    renderPanel();
    await screen.findByLabelText('New session in api');

    expect(screen.getByRole('list', { name: 'Sessions in app' })).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Sessions in api' })).toBeNull();
    expect(useSessionsPanelStore.getState().collapsed).toEqual(['a1/w:api']);

    fireEvent.click(screen.getByRole('button', { name: /^app/, expanded: true }));

    expect(screen.queryByRole('list', { name: 'Sessions in app' })).toBeNull();
    expect(useSessionsPanelStore.getState().collapsed).toEqual(['a1/w:api', 'a1/w:app']);
  });
});
