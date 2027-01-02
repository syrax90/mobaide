/**
 * The four last-used-launch behaviours that exist only in the container.
 *
 * `applyLaunchPrefs` / `launchPrefsFromState` and the store's read-side
 * sanitising are covered by their own suites; what cannot be reached from
 * either is the wiring — the reducer's lazy seed, the pin taken before the
 * round trip, the per-write guard around a refused `setItem`, and the
 * one-shot workspace pre-fill effect.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useLayoutEffect } from 'react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../../test/localStorageStub';
import type { CustomAgentType } from '../../../api/customAgentTypeRepository';
import type { WorkspaceInfo } from '../../../api/workspaceRepository';
import type { CreateSessionRequest } from '../../../api/sessionRepository';
import type { WorktreeBases } from '../../../api/gitRepository';
import type { SessionResponse } from '../../../protocol/dto/session';
import type { LaunchPrefs } from '../../../stores/launchPrefsStore';

// No agent token means no URL, so the wizard's agent channel never constructs a
// socket — the same seam the other screen suites use.
vi.mock('../../../auth/agentTokens', () => ({
  ensureAgentToken: () => Promise.resolve(null),
  clearAgentToken: () => undefined,
}));

const api = vi.hoisted(
  (): {
    workspaces: WorkspaceInfo[];
    /** How many times the workspace list was fetched. */
    workspaceLists: number;
    workspaceWrites: { name: string; path: string }[];
    requests: CreateSessionRequest[];
    create: (request: CreateSessionRequest) => Promise<SessionResponse>;
    /** `refresh`: the picker's Refresh asked the agent to fetch again. */
    worktreeBases: (refresh: boolean, workspaceName: string) => Promise<WorktreeBases>;
    /** The agent's `GET /api/version` body; null keeps the default probe below. */
    capabilities: unknown;
  } => ({
    workspaces: [],
    workspaceLists: 0,
    workspaceWrites: [],
    requests: [],
    create: () => Promise.reject(new Error('createSession is not stubbed')),
    worktreeBases: () => Promise.reject(new Error('listWorktreeBases is not stubbed')),
    capabilities: null,
  }),
);

vi.mock('../../../api/workspaceRepository', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/workspaceRepository')>();
  const { workspaceInfoSchema } = await import('../../../protocol/dto/workspaces');
  return {
    ...actual,
    listWorkspaces: () => {
      api.workspaceLists += 1;
      return Promise.resolve(api.workspaces);
    },
    // Deliberately leaves `api.workspaces` alone: the list the wizard refetches
    // after a create has not caught up with it yet.
    createWorkspace: (_agentId: string, body: { name: string; path: string }) => {
      api.workspaceWrites.push({ name: body.name, path: body.path });
      return Promise.resolve(
        workspaceInfoSchema.parse({ name: body.name, path: body.path, order: 2 }),
      );
    },
  };
});

vi.mock('../../../api/sessionRepository', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/sessionRepository')>();
  return {
    ...actual,
    createSession: (_agentId: string, request: CreateSessionRequest) => {
      api.requests.push(request);
      return api.create(request);
    },
  };
});

/** The custom agent types that the computer keeps, and whether its Mobaide keeps any. */
const custom = vi.hoisted((): { local: boolean; types: CustomAgentType[]; reads: string[] } => ({
  local: false,
  types: [],
  reads: [],
}));

vi.mock('../../../api/customAgentTypeRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/customAgentTypeRepository')>()),
  listAgentCustomAgentTypes: (agentId: string) => {
    custom.reads.push(agentId);
    return Promise.resolve({ types: custom.types });
  },
}));

// Parsed through the real schema so the mode cards read it exactly as they read
// a live probe; Claude and OpenCode reported present keep their config steps
// reachable.
vi.mock('../../../api/agentCapabilities', async () => {
  const { agentVersionSchema } = await import('../../../protocol/dto/agentVersion');
  const info = () => agentVersionSchema.parse({
    name: 'agent-1',
    server_version: '1.0.0',
    protocol_versions: [8],
    min_client_version: 1,
    capabilities: {
      cli: { claude: { available: true }, opencode: { available: true } },
      git: { worktree_base: true },
      ...(custom.local ? { custom_agent_types: { local: true } } : {}),
    },
  });
  return {
    fetchAgentCapabilities: () =>
      Promise.resolve(api.capabilities === null ? info() : agentVersionSchema.parse(api.capabilities)),
  };
});

vi.mock('../../../api/gitRepository', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/gitRepository')>();
  return {
    ...actual,
    listWorktreeBases: (_agentId: string, workspaceName: string, refresh = false) =>
      api.worktreeBases(refresh, workspaceName),
  };
});

vi.mock('../../../api/sessionModeOrderRepository', () => ({
  getSessionModeOrder: () =>
    Promise.resolve({ order: [], version: 0, updated_at: '1970-01-01T00:00:00Z' }),
  saveSessionModeOrder: (order: readonly string[]) =>
    Promise.resolve({ order: [...order], version: 1, updated_at: '1970-01-01T00:00:00Z' }),
}));

// Before any persisted store is imported.
stubLocalStorage();

const { workspaceInfoSchema } = await import('../../../protocol/dto/workspaces');
const { sessionResponseSchema } = await import('../../../protocol/dto/session');
const { queryKeys } = await import('../../../lib/queryKeys');
const { useLastSessionStore } = await import('../../../stores/lastSessionStore');
const { useLaunchPrefsStore } = await import('../../../stores/launchPrefsStore');
const { stopAllRealtime } = await import('../../../realtime');
const { NewSession } = await import('./NewSession');

const STORAGE_KEY = 'mobaide-launch-prefs';

const NO_PREFS: LaunchPrefs = {
  claude: null,
  autoScan: null,
  codex: null,
  antigravity: null,
  opencode: null,
  copilot: null,
  cursor: null,
  junie: null,
  pi: null,
  richAnswers: {},
  lastWorkspaceName: null,
};

/** What a Claude launch off an untouched wizard files. */
const CLAUDE_AT_DEFAULTS = {
  model: null,
  effort: 'high',
  fastMode: false,
  ultracode: false,
  appendSystemPrompt: '',
  skipPermissions: false,
  noMemory: false,
  planMode: false,
  debug: false,
  focusMode: true,
  terminalUi: false,
  codeMode: false,
};

const workspace = (name: string): WorkspaceInfo =>
  workspaceInfoSchema.parse({ name, path: `/srv/${name}` });

const gitWorkspace = (name: string): WorkspaceInfo =>
  workspaceInfoSchema.parse({ name, path: `/srv/${name}`, is_git: true });

const session = (sessionId: string): SessionResponse =>
  sessionResponseSchema.parse({
    session_id: sessionId,
    state: 'running',
    created_at: '2026-08-12T10:00:00Z',
  });

async function seedPrefs(state: Record<string, unknown>) {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ state, version: 0 }));
  await useLaunchPrefsStore.persist.rehydrate();
}

function persistedPrefs(): Partial<LaunchPrefs> {
  const raw = window.localStorage.getItem(STORAGE_KEY);
  if (raw === null) return {};
  return (JSON.parse(raw) as { state: Partial<LaunchPrefs> }).state;
}

interface Deferred {
  promise: Promise<SessionResponse>;
  settle: (value: SessionResponse) => void;
}

/** A create the test holds open, so the wizard can be driven mid-flight. */
function deferredSession(): Deferred {
  let settle!: (value: SessionResponse) => void;
  const promise = new Promise<SessionResponse>((resolve) => {
    settle = resolve;
  });
  return { promise, settle };
}

let client: QueryClient;
/** One entry per location the router actually navigated to. */
const visited: string[] = [];

function Probe() {
  const location = useLocation();
  const navigate = useNavigate();
  // A layout effect runs in the commit that renders the location below, so an
  // assertion that sees the new URL also sees it here.
  useLayoutEffect(() => {
    visited.push(location.search);
  }, [location]);
  return (
    <>
      <span data-testid="location">{`${location.pathname}${location.search}`}</span>
      {/* The only way to exercise browser Back, which the wizard's own Back
          button deliberately does not imitate. */}
      <button
        type="button"
        data-testid="history-back"
        onClick={() => {
          void navigate(-1);
        }}
      />
    </>
  );
}

const currentPath = (): string | null => screen.getByTestId('location').textContent;

async function renderWizard(search = '') {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/agents/agent-1/new-session${search}`]}>
        <Probe />
        <Routes>
          <Route path="/agents/:agentId/new-session" element={<NewSession />} />
          {/* A destination for the create's navigate, so no location goes unmatched. */}
          <Route path="/agents/:agentId/sessions/:sessionId" element={<p>terminal</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  // Every step is gated on the workspace list, and so is the pre-fill effect.
  await waitFor(() => {
    expect(screen.queryByText('Loading workspaces…')).not.toBeInTheDocument();
  });
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.workspaces = [workspace('alpha'), workspace('beta')];
  api.workspaceLists = 0;
  api.workspaceWrites.length = 0;
  api.requests.length = 0;
  api.create = () => Promise.resolve(session('s-new'));
  api.worktreeBases = () => Promise.reject(new Error('listWorktreeBases is not stubbed'));
  api.capabilities = null;
  visited.length = 0;
  custom.local = false;
  custom.types = [];
  custom.reads.length = 0;
  // setState writes back through the persist middleware, so reset the
  // in-memory singleton first and clear storage after.
  useLaunchPrefsStore.setState(NO_PREFS);
  useLastSessionStore.setState({ lastUsedSessionIds: {} });
  window.localStorage.clear();
});

afterEach(() => {
  // First: the refused-write test leaves `setItem` throwing, which every reset
  // below would otherwise trip over.
  vi.restoreAllMocks();
  cleanup();
  stopAllRealtime();
  client.clear();
  useLaunchPrefsStore.setState(NO_PREFS);
  useLastSessionStore.setState({ lastUsedSessionIds: {} });
  window.localStorage.clear();
});

describe('NewSession launch prefs', () => {
  it('opens the Options step on the stored Claude options', async () => {
    await seedPrefs({
      claude: {
        ...CLAUDE_AT_DEFAULTS,
        model: 'sonnet',
        effort: 'max',
        skipPermissions: true,
        appendSystemPrompt: 'be terse',
      },
    });

    await renderWizard('?step=config&mode=claude&workspace=alpha');

    expect(screen.getByRole('heading', { name: 'Claude code session' })).toBeInTheDocument();
    expect(screen.getByLabelText('Model')).toHaveValue('sonnet');
    expect(screen.getByLabelText('Effort')).toHaveValue('max');
    expect(screen.getByLabelText('Skip permissions')).toBeChecked();
    expect(screen.getByLabelText('Append system prompt (optional)')).toHaveValue('be terse');
  });

  it('keeps the Effort picker usable with Ultracode on', async () => {
    // Ultracode is a separate toggle that leaves the effort unchanged, so the
    // picker must not lock the selection the agent now sends with it.
    await seedPrefs({ claude: { ...CLAUDE_AT_DEFAULTS, effort: 'medium', ultracode: true } });

    await renderWizard('?step=config&mode=claude&workspace=alpha');

    expect(screen.getByLabelText('Effort')).toBeEnabled();
    expect(screen.getByLabelText('Effort')).toHaveValue('medium');
  });

  it('completes a launch whose preference writes storage refuses', async () => {
    await renderWizard('?step=config&mode=claude&workspace=alpha');
    fireEvent.click(screen.getByLabelText('Skip permissions'));
    // A full quota, private mode, a partitioned context: `persist` calls
    // `setItem` on every `set` with no guard of its own, and an escaping throw
    // is routed to the mutation's `onError` — reporting a session the agent has
    // already started as a failed launch.
    vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/agent-1/sessions/s-new');
    });
    // The seed the terminal screen needs before the reconciling snapshot lands.
    expect(client.getQueryData(queryKeys.sessions('agent-1'))).toEqual([session('s-new')]);
    // Nothing durable survived, which is the whole cost of catching.
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    // One guard per write, not one around both: the throw on the options must
    // not swallow the workspace name behind it. `set` lands the in-memory half
    // before `persist` throws, so both halves are observable here.
    expect(useLaunchPrefsStore.getState().claude).toEqual({
      ...CLAUDE_AT_DEFAULTS,
      skipPermissions: true,
    });
    expect(useLaunchPrefsStore.getState().lastWorkspaceName).toBe('alpha');
  });

  it('files the options the launch carried, not one toggled while it was in flight', async () => {
    const pending = deferredSession();
    api.create = () => pending.promise;

    await renderWizard('?step=config&mode=claude&workspace=alpha');
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await screen.findByRole('button', { name: 'Creating…' });

    // Only Back, Create and Cancel are gated while submitting, so this is a
    // real user act — and the request already on the wire says nothing of it.
    fireEvent.click(screen.getByLabelText('Skip permissions'));
    expect(screen.getByLabelText('Skip permissions')).toBeChecked();

    await act(async () => {
      pending.settle(session('s-new'));
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/agent-1/sessions/s-new');
    });
    expect(api.requests[0]?.claude_options?.skip_permissions).toBe(false);
    expect(persistedPrefs().claude).toEqual(CLAUDE_AT_DEFAULTS);
  });

  it('pre-selects the last launched workspace with a single replacing write', async () => {
    await seedPrefs({ lastProjectName: 'beta' });

    await renderWizard();

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^beta/ })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });
    // It only highlights. Now that picking a workspace advances, a pre-fill that
    // went through the same path would launch the wizard past a step the user
    // never saw.
    expect(screen.getByRole('heading', { name: 'Where should it run?' })).toBeInTheDocument();
    expect(currentPath()).toBe('/agents/agent-1/new-session?step=workspace&workspace=beta');
    // The latch is what keeps the clamp effect and this one from trading URLs.
    expect(visited).toEqual(['', '?step=workspace&workspace=beta']);
  });

  it('leaves the URL alone when the stored workspace is no longer on the agent', async () => {
    await seedPrefs({ lastProjectName: 'ghost' });

    await renderWizard();

    expect(screen.getByRole('heading', { name: 'Where should it run?' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^beta/ })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
    expect(currentPath()).toBe('/agents/agent-1/new-session');
    expect(visited).toEqual(['']);
  });
});

describe('NewSession workspace step', () => {
  const RECENTS_KEY = 'recent_custom_paths::agent-1';

  it('advances to the agent step on the workspace row itself', async () => {
    await renderWizard();

    fireEvent.click(screen.getByRole('button', { name: /^alpha/ }));

    expect(await screen.findByRole('heading', { name: 'What should it run?' })).toBeInTheDocument();
    expect(currentPath()).toBe('/agents/agent-1/new-session?step=mode&workspace=alpha');
    // One history write for one click: a replace of this entry followed by a
    // push of the next races the data router's abort rule, and the dropped one
    // would be the replace.
    expect(visited).toEqual(['', '?step=mode&workspace=alpha']);
  });

  it('brings the picked row back highlighted on the wizard own Back', async () => {
    await renderWizard();
    fireEvent.click(screen.getByRole('button', { name: /^alpha/ }));
    await screen.findByRole('heading', { name: 'What should it run?' });

    fireEvent.click(screen.getByRole('button', { name: 'Back' }));

    expect(await screen.findByRole('heading', { name: 'Where should it run?' })).toBeInTheDocument();
    expect(currentPath()).toBe('/agents/agent-1/new-session?step=workspace&workspace=alpha');
    expect(screen.getByRole('button', { name: /^alpha/ })).toHaveAttribute('aria-pressed', 'true');
  });

  it('returns to the workspace step it came from on browser Back', async () => {
    // The stated cost of the single push: Back undoes the pick rather than
    // preserving it, because the entry it returns to predates the click.
    await renderWizard();
    fireEvent.click(screen.getByRole('button', { name: /^alpha/ }));
    await screen.findByRole('heading', { name: 'What should it run?' });

    fireEvent.click(screen.getByTestId('history-back'));

    expect(await screen.findByRole('heading', { name: 'Where should it run?' })).toBeInTheDocument();
    expect(currentPath()).toBe('/agents/agent-1/new-session');
    expect(screen.getByRole('button', { name: /^alpha/ })).toHaveAttribute('aria-pressed', 'false');
  });

  it('advances on a recent directory, carrying it in the URL', async () => {
    // Seeded before the render: the recents read is a mount effect.
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(['/srv/two']));
    await renderWizard();

    fireEvent.click(screen.getByRole('button', { name: '/srv/two' }));

    expect(await screen.findByRole('heading', { name: 'What should it run?' })).toBeInTheDocument();
    // `URLSearchParams` form-encodes the separators; `parseWizardLocation`
    // reads them back through the same API.
    expect(currentPath()).toBe('/agents/agent-1/new-session?step=mode&path=%2Fsrv%2Ftwo');
  });

  it('keeps a recent that is not an absolute path on the step, under its error', async () => {
    // Only a hand-edited blob can hold one — `noteRecentPath` is fed cwds the
    // launch already validated — but the guard is what keeps it from flashing
    // the next step and being bounced back by the clamp.
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(['srv/two']));
    await renderWizard();

    fireEvent.click(screen.getByRole('button', { name: 'srv/two' }));

    expect(screen.getByRole('heading', { name: 'Where should it run?' })).toBeInTheDocument();
    expect(screen.getByLabelText('Absolute path')).toHaveValue('srv/two');
    expect(screen.getByText('Path must be absolute')).toBeInTheDocument();
    expect(visited).toEqual(['']);
  });

});

describe('NewSession create workspace', () => {
  const openCreateDialog = (): HTMLElement => {
    fireEvent.click(screen.getByRole('button', { name: /Create new workspace…/ }));
    return screen.getByRole('dialog', { name: 'New workspace' });
  };

  function saveWorkspace(dialog: HTMLElement, name: string) {
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: name } });
    fireEvent.change(within(dialog).getByLabelText('Path'), { target: { value: `/srv/${name}` } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  }

  it('advances to the agent step with the new workspace the list has not caught up with', async () => {
    await renderWizard();

    saveWorkspace(openCreateDialog(), 'gamma');

    expect(await screen.findByRole('heading', { name: 'What should it run?' })).toBeInTheDocument();
    expect(api.workspaceWrites).toEqual([{ name: 'gamma', path: '/srv/gamma' }]);
    // The dialog's refetch has landed and still lacks `gamma`, so only the seed
    // keeps the clamp from sending an unknown `?workspace=` back to step one.
    expect(api.workspaceLists).toBe(2);
    expect(
      client.getQueryData<WorkspaceInfo[]>(queryKeys.workspaces('agent-1'))?.map((row) => row.name),
    ).toEqual(['alpha', 'beta', 'gamma']);
    expect(currentPath()).toBe('/agents/agent-1/new-session?step=mode&workspace=gamma');
    expect(visited).toEqual(['', '?step=mode&workspace=gamma']);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('drops a half-typed one-off path in favour of the created workspace', async () => {
    await renderWizard();
    fireEvent.change(screen.getByLabelText('Absolute path'), {
      target: { value: '/srv/typed' },
    });

    saveWorkspace(openCreateDialog(), 'gamma');
    await screen.findByRole('heading', { name: 'What should it run?' });
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));

    // Typing never reached the URL, so no navigation would clear the field:
    // left behind, it would outrank the created row and be what Continue sends.
    expect(await screen.findByRole('heading', { name: 'Where should it run?' })).toBeInTheDocument();
    expect(screen.getByLabelText('Absolute path')).toHaveValue('');
    expect(screen.getByRole('button', { name: /^gamma/ })).toHaveAttribute('aria-pressed', 'true');
  });

});

describe('NewSession worktree options', () => {
  beforeEach(() => {
    // `is_git` defaults to **false** in `workspaceInfoSchema`, so the default
    // fixture renders no worktree group at all.
    api.workspaces = [gitWorkspace('alpha')];
  });

  it('gives the field back the branch the user already typed', async () => {
    await renderWizard('?step=config&mode=claude&workspace=alpha');

    const worktree = screen.getByLabelText('Create worktree');
    fireEvent.click(worktree);
    fireEvent.change(screen.getByLabelText('Branch name (optional)'), {
      target: { value: 'feature/my-change' },
    });

    // Unticking hides the field but must not discard the draft — the reducer
    // keeps it, exactly as both mobile clients do.
    fireEvent.click(worktree);
    fireEvent.click(worktree);

    expect(screen.getByLabelText('Branch name (optional)')).toHaveValue('feature/my-change');
  });

  const BASES: WorktreeBases = {
    default: 'origin/main',
    last_used: 'origin/develop',
    refs: [
      { ref: 'origin/main', kind: 'remote', subject: null, committed_at: null },
      { ref: 'origin/develop', kind: 'remote', subject: null, committed_at: null },
      { ref: 'wip', kind: 'local', subject: null, committed_at: null },
    ],
    fetch_failed: false,
  };
  const baseTrigger = (): HTMLElement => screen.getByRole('button', { name: /^Base branch/ });
  const FRESH: WorktreeBases = {
    ...BASES,
    refs: [...BASES.refs, { ref: 'origin/fresh', kind: 'remote', subject: null, committed_at: null }],
  };

  it('Refresh asks the agent to fetch again, keeps the list meanwhile and swaps in the answer', async () => {
    const asked: boolean[] = [];
    let answer!: (bases: WorktreeBases) => void;
    api.worktreeBases = (refresh) => {
      asked.push(refresh);
      if (!refresh) return Promise.resolve(BASES);
      return new Promise<WorktreeBases>((resolve) => {
        answer = resolve;
      });
    };
    await renderWizard('?step=config&mode=claude&workspace=alpha');
    fireEvent.click(screen.getByLabelText('Create worktree'));
    await waitFor(() => {
      expect(baseTrigger()).toHaveTextContent('origin/develop');
    });
    fireEvent.click(baseTrigger());

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    const busy = await screen.findByRole('button', { name: 'Refreshing…' });
    expect(busy).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(busy);
    expect(screen.getByRole('option', { name: /wip/ })).toBeInTheDocument();
    await act(async () => {
      answer(FRESH);
      await Promise.resolve();
    });

    expect(await screen.findByRole('option', { name: /origin\/fresh/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toHaveAttribute('aria-disabled', 'false');
    expect(asked).toEqual([false, true]);
  });

  it('a Refresh still running for another workspace does not block Refresh here', async () => {
    api.workspaces = [gitWorkspace('alpha'), gitWorkspace('beta')];
    const refreshed: string[] = [];
    api.worktreeBases = (refresh, workspaceName) => {
      if (!refresh) return Promise.resolve(BASES);
      refreshed.push(workspaceName);
      return workspaceName === 'alpha'
        ? new Promise<WorktreeBases>(() => undefined)
        : Promise.resolve(FRESH);
    };
    await renderWizard('?step=config&mode=claude&workspace=alpha');
    fireEvent.click(screen.getByLabelText('Create worktree'));
    await waitFor(() => {
      expect(baseTrigger()).toHaveTextContent('origin/develop');
    });
    fireEvent.click(baseTrigger());
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    await screen.findByRole('button', { name: 'Refreshing…' });

    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    await screen.findByRole('heading', { name: 'What should it run?' });
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    await screen.findByRole('heading', { name: 'Where should it run?' });
    fireEvent.click(screen.getByRole('button', { name: /^beta/ }));
    await screen.findByRole('heading', { name: 'What should it run?' });
    fireEvent.click(screen.getByRole('button', { name: /^Claude/ }));
    await waitFor(() => {
      expect(baseTrigger()).toHaveTextContent('origin/develop');
    });
    fireEvent.click(baseTrigger());
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));

    expect(await screen.findByRole('option', { name: /origin\/fresh/ })).toBeInTheDocument();
    expect(refreshed).toEqual(['alpha', 'beta']);
  });

  it('a failed Refresh keeps the list and says so until a Refresh answers', async () => {
    let refreshes = 0;
    api.worktreeBases = (refresh) => {
      if (!refresh) return Promise.resolve(BASES);
      refreshes += 1;
      return refreshes === 1 ? Promise.reject(new Error('offline')) : Promise.resolve(FRESH);
    };
    await renderWizard('?step=config&mode=claude&workspace=alpha');
    fireEvent.click(screen.getByLabelText('Create worktree'));
    await waitFor(() => {
      expect(baseTrigger()).toHaveTextContent('origin/develop');
    });
    fireEvent.click(baseTrigger());

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText(/couldn.t refresh branches/i)).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /wip/ })).toBeInTheDocument();
    expect(baseTrigger()).toHaveTextContent('origin/develop');

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByRole('option', { name: /origin\/fresh/ })).toBeInTheDocument();
    expect(screen.queryByText(/couldn.t refresh branches/i)).not.toBeInTheDocument();
  });

  it('launches from the preselected base, then from a manual pick', async () => {
    api.worktreeBases = () => Promise.resolve(BASES);
    await renderWizard('?step=config&mode=claude&workspace=alpha');

    fireEvent.click(screen.getByLabelText('Create worktree'));
    await waitFor(() => {
      expect(baseTrigger()).toHaveTextContent('origin/develop');
    });
    fireEvent.click(baseTrigger());
    fireEvent.click(screen.getByRole('option', { name: /wip/ }));
    expect(baseTrigger()).toHaveTextContent('wip');

    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await waitFor(() => {
      expect(api.requests).toHaveLength(1);
    });
    expect(api.requests[0]?.claude_options).toMatchObject({ worktree: true, base_branch: 'wip' });
  });

  it('still launches, on the agent default, when the list fails', async () => {
    api.worktreeBases = () => Promise.reject(new Error('boom'));
    await renderWizard('?step=config&mode=claude&workspace=alpha');

    fireEvent.click(screen.getByLabelText('Create worktree'));
    expect(await screen.findByText('Couldn’t load branches')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await waitFor(() => {
      expect(api.requests).toHaveLength(1);
    });
    expect(api.requests[0]?.claude_options).toMatchObject({ worktree: true, base_branch: null });
  });
});

describe('NewSession launch error', () => {
  it('stays with the agent that failed: picking another one clears it', async () => {
    api.create = () => Promise.reject(new Error('Maximum session limit (10) reached'));
    await renderWizard('?step=config&mode=claude&workspace=alpha');
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    expect(await screen.findByText(/Maximum session limit/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    await screen.findByRole('heading', { name: 'What should it run?' });
    fireEvent.click(screen.getByRole('button', { name: /^OpenCode/ }));

    expect(await screen.findByRole('button', { name: 'Create session' })).toBeInTheDocument();
    expect(currentPath()).toContain('mode=opencode');
    expect(screen.queryByText(/Maximum session limit/)).not.toBeInTheDocument();
  });
});

describe('NewSession OpenCode provider sign-in', () => {
  const SIGN_IN: CreateSessionRequest = {
    project_name: 'alpha',
    cwd: undefined,
    rows: 24,
    cols: 80,
    cli: 'opencode',
    opencode_options: { auto_approve: false, connect: true, code_mode: true, worktree: false },
    worktree: false,
    ui: 'terminal',
  };

  it('sends a bare terminal sign-in and files no OpenCode launch options', async () => {
    api.workspaces = [gitWorkspace('alpha')];
    let fail!: (reason: Error) => void;
    api.create = () =>
      new Promise<SessionResponse>((_resolve, reject) => {
        fail = reject;
      });
    await renderWizard('?step=config&mode=opencode&workspace=alpha');
    fireEvent.click(screen.getByLabelText('Auto-approve permissions (dangerous)'));
    fireEvent.click(screen.getByLabelText('Create worktree'));

    // A launch that failed leaves its options pinned for filing; the sign-in
    // that follows in the same wizard must not file them as its own.
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));
    await screen.findByRole('button', { name: 'Creating…' });
    await act(async () => {
      fail(new Error('agent unreachable'));
      await Promise.resolve();
    });
    await screen.findByRole('button', { name: 'Create session' });
    api.create = () => Promise.resolve(session('s-new'));

    fireEvent.click(screen.getByRole('button', { name: 'Connect a provider…' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/agent-1/sessions/s-new');
    });
    expect(api.requests).toHaveLength(2);
    expect(api.requests[0]?.opencode_options).toMatchObject({ auto_approve: true, connect: false });
    expect(api.requests[1]).toEqual(SIGN_IN);
    expect(useLaunchPrefsStore.getState().opencode).toBeNull();
    expect(persistedPrefs().opencode ?? null).toBeNull();
  });
});

describe('NewSession custom agent types', () => {
  const addCard = (): HTMLElement => screen.getByRole('button', { name: /^Add custom agent/ });

  it("shows the types of the computer's own list and lets the user add one", async () => {
    custom.local = true;
    custom.types = [
      { id: 'ab12cd34ef56', name: 'Aider', command: 'aider', createdAt: 'c', updatedAt: 'u' },
    ];
    await renderWizard('?step=mode&workspace=alpha');

    expect(await screen.findByRole('button', { name: /^Aider/ })).toBeInTheDocument();
    expect(custom.reads).toEqual(['agent-1']);
    expect(addCard()).toHaveAttribute('aria-disabled', 'false');
    expect(addCard()).toHaveAccessibleDescription('Name + launch command, saved on this computer');

    fireEvent.click(addCard());
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('asks for an update of a computer that keeps no list, and reads no list for it', async () => {
    await renderWizard('?step=mode&workspace=alpha');

    await waitFor(() => {
      expect(addCard()).toHaveAttribute('aria-disabled', 'true');
    });
    expect(addCard()).toHaveAccessibleDescription(
      'Update Mobaide on this computer to use custom agent types.',
    );
    fireEvent.click(addCard());
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(custom.reads).toEqual([]);
  });
});

describe('NewSession capability probe', () => {
  it('drops the capabilities cache with the visit, so re-entry starts from a fresh probe', async () => {
    await renderWizard();
    const key = queryKeys.agentCapabilities('agent-1');
    await waitFor(() => {
      expect(client.getQueryData(key)).toBeDefined();
    });

    cleanup();

    // gcTime: 0 pins the entry to the visit: with a cross-visit cache,
    // `refetchOnMount: 'always'` would serve the previous visit's response
    // while the re-probe is in flight, keeping a since-downgraded agent's
    // stale `model_details` (catalog efforts like `ultra`) selectable and
    // reconciled-to until the refetch lands.
    await waitFor(() => {
      expect(client.getQueryData(key)).toBeUndefined();
    });
  });
});

describe('NewSession — Rich answers', () => {
  const RICH_AGENT = {
    name: 'agent-1',
    server_version: '1.0.0',
    protocol_versions: [8],
    min_client_version: 1,
    capabilities: {
      cli: { claude: { available: true }, cursor: { available: true } },
      git: { worktree_base: true },
      chat: {
        claude: { resume: true, rich_answers: true },
        cursor: { resume: true, rich_answers: true },
      },
    },
  };

  function seedServerInfo(richAnswers: boolean): void {
    client.setQueryData(queryKeys.serverInfo(), {
      serverVersion: '1.0.0',
      protocolVersions: [8],
      minClientVersion: 1,
      googleClientId: null,
      appleWebClientId: null,
      richAnswers,
    });
  }

  it.each(['claude', 'cursor'])('sends rich_answers with a %s chat the user turned it on for, and remembers the choice', async (kind) => {
    api.capabilities = RICH_AGENT;
    seedServerInfo(true);

    await renderWizard(`?step=config&mode=${kind}&workspace=alpha`);
    fireEvent.click(await screen.findByLabelText('Rich answers (beta)'));
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/agent-1/sessions/s-new');
    });
    expect(api.requests[0]).toMatchObject({ ui: 'chat', rich_answers: true });
    expect(persistedPrefs().richAnswers).toEqual({ [kind]: true });
  });

  it('offers nothing and sends no field while the central server turns cards off', async () => {
    api.capabilities = RICH_AGENT;
    seedServerInfo(false);
    await seedPrefs({ claude: CLAUDE_AT_DEFAULTS, richAnswers: { claude: true } });

    await renderWizard('?step=config&mode=claude&workspace=alpha');
    // Shown once the agent's chat capability is in: the probe has answered.
    await screen.findByRole('button', { name: 'Continue a session…' });
    expect(screen.queryByLabelText('Rich answers (beta)')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create session' }));

    await waitFor(() => {
      expect(currentPath()).toBe('/agents/agent-1/sessions/s-new');
    });
    expect(api.requests[0]?.ui).toBe('chat');
    expect(api.requests[0] !== undefined && Object.hasOwn(api.requests[0], 'rich_answers')).toBe(false);
  });
});
