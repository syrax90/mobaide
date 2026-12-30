import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../../api/agentRepository';
import { toApiError } from '../../api/errors';
import { agentSettingsSchema, type AgentSettings } from '../../protocol/dto/agentSettings';
import { agentVersionSchema, type AgentVersionInfo } from '../../protocol/dto/agentVersion';
import {
  previewGrantSchema,
  type PreviewGrant,
  type PreviewsResponse,
} from '../../protocol/dto/previews';
import { PREVIEW_TEXT } from '../../previews/previewText';
import { applyAgentEvent } from '../../realtime/queryBridge';
import { markSessionsSynced, resetSessionsSynced } from '../../realtime/__testing__/sessionsSynced';
import { useSecureChannelStore } from '../../securechannel/runtime';
import { applyPreviewsSnapshot } from '../../realtime/previewsCache';
import { queryKeys } from '../../lib/queryKeys';
import { VOICE_UNREACHABLE_POLL_MS } from '../../voice/useVoiceStatus';
import { AgentSettingsDialog } from './AgentSettingsDialog';

vi.mock('../../realtime/useAgentEvents', () => ({
  useAgentEvents: () => undefined,
}));

/** The agent's answers, and how often it was asked. */
const agentApi = vi.hoisted(
  (): {
    version: () => Promise<AgentVersionInfo>;
    settings: () => Promise<AgentSettings>;
    allowPreviews: (allowed: boolean) => Promise<AgentSettings>;
    previews: () => Promise<PreviewsResponse>;
    stopPreview: (grantId: string) => Promise<void>;
    continueChats: (enabled: boolean) => Promise<AgentSettings>;
    probes: number;
    reads: number;
    previewReads: number;
  } => ({
    version: () => Promise.reject(new Error('set by each test')),
    settings: () => Promise.reject(new Error('set by each test')),
    allowPreviews: () => Promise.reject(new Error('set by each test')),
    previews: () => Promise.reject(new Error('set by each test')),
    stopPreview: () => Promise.reject(new Error('set by each test')),
    continueChats: () => Promise.reject(new Error('set by each test')),
    probes: 0,
    reads: 0,
    previewReads: 0,
  }),
);

vi.mock('../../api/agentCapabilities', () => ({
  fetchAgentCapabilities: (): Promise<AgentVersionInfo> => {
    agentApi.probes += 1;
    return agentApi.version();
  },
}));

vi.mock('../../api/agentSettingsRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/agentSettingsRepository')>()),
  getAgentSettings: (): Promise<AgentSettings> => {
    agentApi.reads += 1;
    return agentApi.settings();
  },
  setContinueInterruptedChats: (_agentId: string, enabled: boolean): Promise<AgentSettings> =>
    agentApi.continueChats(enabled),
}));

vi.mock('../../api/previewRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/previewRepository')>()),
  setPreviewsAllowed: (_agentId: string, allowed: boolean): Promise<AgentSettings> =>
    agentApi.allowPreviews(allowed),
  getPreviews: (): Promise<PreviewsResponse> => {
    agentApi.previewReads += 1;
    return agentApi.previews();
  },
  deletePreview: (_agentId: string, grantId: string): Promise<void> => agentApi.stopPreview(grantId),
}));

const AGENT: Agent = {
  agentId: 'a1',
  name: 'laptop',
  online: true,
  createdAt: '2026-11-01T00:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: null,
  supportsUninstall: false,
  supportsDeviceOrders: false,
  strictMode: false,
};

const WITH_KEEP_AWAKE = agentVersionSchema.parse({
  name: 'mobaide-agent',
  server_version: '1.5.0',
  protocol_versions: [7],
  min_client_version: 1,
  capabilities: { agent_settings: { keep_awake: true } },
});

const OFF = agentSettingsSchema.parse({
  keep_awake: { enabled: false, state: 'off', message: null },
});

const WITH_PREVIEWS_SWITCH = agentVersionSchema.parse({
  ...WITH_KEEP_AWAKE,
  capabilities: { agent_settings: { keep_awake: true, previews: true } },
});

const ALLOWED = agentSettingsSchema.parse({
  keep_awake: { enabled: false, state: 'off', message: null },
  previews: { allowed: true },
});

/** `GET /api/previews` of a computer with these previews open. */
const open = (grants: PreviewGrant[]): PreviewsResponse => ({
  enabled: true,
  reason: undefined,
  grants,
  candidates: [],
});

const UNREACHABLE = `Couldn’t reach ${AGENT.name}. Is it online?`;
const CHECKING = `Checking ${AGENT.name}…`;
const SETTING = `Keep ${AGENT.name} awake`;

const offline = (): Promise<never> => Promise.reject(new Error('the agent is offline'));
const noAnswer = (): Promise<never> => new Promise<never>(() => undefined);
/** From here on the agent answers. */
const comeBack = () => {
  agentApi.version = () => Promise.resolve(WITH_KEEP_AWAKE);
  agentApi.settings = () => Promise.resolve(OFF);
};

let client: QueryClient;

const dialog = (agent: Agent) => (
  <QueryClientProvider client={client}>
    <AgentSettingsDialog agent={agent} onClose={() => undefined} />
  </QueryClientProvider>
);
const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  comeBack();
  agentApi.previews = () => Promise.resolve(open([]));
  agentApi.probes = 0;
  agentApi.reads = 0;
  agentApi.previewReads = 0;
});

afterEach(() => {
  cleanup();
  resetSessionsSynced();
  useSecureChannelStore.setState(useSecureChannelStore.getInitialState(), true);
  vi.useRealTimers();
});

describe('AgentSettingsDialog for an agent that did not answer', () => {
  it.each([
    [
      'the capability probe',
      () => {
        agentApi.version = offline;
      },
    ],
    [
      'the settings read',
      () => {
        agentApi.settings = offline;
      },
    ],
  ])('asks again by itself after %s failed, then stops asking', async (_label, goAway) => {
    goAway();
    render(dialog(AGENT));
    await advance(1);
    expect(screen.getByRole('alert')).toHaveTextContent(UNREACHABLE);
    expect(screen.queryByRole('checkbox')).toBeNull();

    comeBack();
    await advance(VOICE_UNREACHABLE_POLL_MS);
    // After a failed probe the settings are read only once it answers.
    await advance(1);

    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('checkbox', { name: SETTING })).not.toBeChecked();
    const asked = { probes: agentApi.probes, reads: agentApi.reads };
    await advance(VOICE_UNREACHABLE_POLL_MS * 3);
    expect({ probes: agentApi.probes, reads: agentApi.reads }).toEqual(asked);
  });

  it('asks again at once when the agent comes back online after a probe with no answer', async () => {
    // A request with no answer never fails, so only the agent list can end it.
    agentApi.version = noAnswer;
    const view = render(dialog({ ...AGENT, online: false }));
    await advance(1);
    expect(screen.getByRole('status')).toHaveTextContent(CHECKING);

    comeBack();
    view.rerender(dialog({ ...AGENT, online: true }));
    // Far less than the retry interval: the agent list's change did this.
    await advance(1);

    expect(screen.queryByText(CHECKING)).toBeNull();
    expect(screen.getByRole('checkbox', { name: SETTING })).toBeInTheDocument();
  });
});

describe('AgentSettingsDialog "Allow previews"', () => {
  const ALLOW = 'Allow previews';

  it.each([
    ['the capability and a previews setting', WITH_PREVIEWS_SWITCH, ALLOWED, true],
    ['no capabilities.agent_settings.previews', WITH_KEEP_AWAKE, ALLOWED, false],
    ['settings without previews', WITH_PREVIEWS_SWITCH, OFF, false],
    [
      'previews: null in the settings',
      WITH_PREVIEWS_SWITCH,
      agentSettingsSchema.parse({ keep_awake: { enabled: false, state: 'off', message: null }, previews: null }),
      false,
    ],
  ])('shows the switch for an agent with %s: %s', async (_label, version, settings, shown) => {
    agentApi.version = () => Promise.resolve(version);
    agentApi.settings = () => Promise.resolve(settings);

    render(dialog(AGENT));
    await advance(1);

    expect(screen.getByRole('checkbox', { name: SETTING })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: ALLOW }) !== null).toBe(shown);
  });

  it.each([
    [
      'secure_channel_required from the agent',
      { detail: { code: 'secure_channel_required', message: 'Use an encrypted device.' } },
      'end-to-end encryption',
    ],
    ['secure_channel_required from the relay', { detail: 'secure_channel_required' }, 'end-to-end encryption'],
    [
      'browsers_cannot_weaken',
      { detail: { code: 'browsers_cannot_weaken', message: 'Use a phone.' } },
      'mobaide-agent previews allow',
    ],
    ['any other refusal', { detail: { code: 'internal', message: 'boom' } }, `Couldn’t save this setting on ${AGENT.name}`],
  ])('explains a save refused with %s', async (_label, body, text) => {
    agentApi.version = () => Promise.resolve(WITH_PREVIEWS_SWITCH);
    agentApi.settings = () => Promise.resolve(ALLOWED);
    agentApi.allowPreviews = () => Promise.reject(toApiError(new Response(null, { status: 403 }), body));
    render(dialog(AGENT));
    await advance(1);

    fireEvent.click(screen.getByRole('checkbox', { name: ALLOW }));
    await advance(1);

    expect(screen.getByRole('alert')).toHaveTextContent(text);
    expect(screen.getByRole('checkbox', { name: ALLOW })).toBeChecked();
  });

  const WITH_STRICT_OPT_IN = agentVersionSchema.parse({
    ...WITH_KEEP_AWAKE,
    capabilities: { agent_settings: { keep_awake: true, previews: true, previews_strict: true } },
  });
  const previews = (allowed: boolean) => agentSettingsSchema.parse({ ...OFF, previews: { allowed } });

  it.each([
    ['an agent from before the consent', WITH_PREVIEWS_SWITCH, false],
    ['the consent given and an older relay', WITH_STRICT_OPT_IN, true],
  ])('says that strict mode keeps previews off with %s', async (_label, version, allowed) => {
    const strict = { enabled: false, reason: 'strict_mode', grants: [] };
    agentApi.version = () => Promise.resolve(version);
    agentApi.settings = () => Promise.resolve(previews(allowed));
    agentApi.previews = () => Promise.resolve({ ...strict, candidates: [] });
    applyPreviewsSnapshot(client, 'a1', strict);
    render(dialog(AGENT));
    await advance(1);
    await advance(1);
    await advance(1);

    expect(screen.getByText(PREVIEW_TEXT.strict)).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: ALLOW })).toBeEnabled();
  });

  it('on a computer in strict mode, turns previews off but never on', async () => {
    const saves: boolean[] = [];
    agentApi.version = () => Promise.resolve(WITH_STRICT_OPT_IN);
    agentApi.settings = () => Promise.resolve(previews(true));
    agentApi.allowPreviews = (allowed) => {
      saves.push(allowed);
      applyPreviewsSnapshot(client, 'a1', { enabled: false, reason: 'strict_mode', grants: [] });
      return Promise.resolve(previews(allowed));
    };
    // The user gave the consent on a phone.
    applyPreviewsSnapshot(client, 'a1', { enabled: true, reason: null, grants: [] });
    render(dialog(AGENT));
    await advance(1);
    const box = () => screen.getByRole('checkbox', { name: ALLOW });
    expect(box()).toBeChecked();

    fireEvent.click(box());
    await advance(1);

    expect(box()).not.toBeChecked();
    expect(box()).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('enrolled phone');
    expect(saves).toEqual([false]);
  });
});

describe('AgentSettingsDialog "Interrupted chats"', () => {
  const CONTINUE = 'Continue interrupted chats after a restart';
  const withSwitch = agentVersionSchema.parse({
    ...WITH_KEEP_AWAKE,
    capabilities: { agent_settings: { keep_awake: true, continue_interrupted_chats: true } },
  });
  const continueChats = (setting: { enabled: boolean } | null) =>
    agentSettingsSchema.parse({ ...OFF, continue_interrupted_chats: setting });

  it.each([
    ['the capability and its value', withSwitch, continueChats({ enabled: false }), true],
    ['no capability', WITH_KEEP_AWAKE, continueChats({ enabled: true }), false],
    ['settings from before the switch', withSwitch, OFF, false],
    ['a null value (it does not reopen chats)', withSwitch, continueChats(null), false],
  ])('shows the switch for an agent with %s: %#', async (_label, version, settings, shown) => {
    agentApi.version = () => Promise.resolve(version);
    agentApi.settings = () => Promise.resolve(settings);

    render(dialog(AGENT));
    await advance(1);

    expect(screen.getByRole('checkbox', { name: SETTING })).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: CONTINUE }) !== null).toBe(shown);
  });

  it('saves the choice, and goes back to the value of the agent when a save fails', async () => {
    const saves: boolean[] = [];
    agentApi.version = () => Promise.resolve(withSwitch);
    agentApi.settings = () => Promise.resolve(continueChats({ enabled: false }));
    agentApi.continueChats = (enabled) => {
      saves.push(enabled);
      return enabled ? Promise.resolve(continueChats({ enabled })) : offline();
    };
    render(dialog(AGENT));
    await advance(1);
    const box = () => screen.getByRole('checkbox', { name: CONTINUE });

    fireEvent.click(box());
    await advance(1);
    expect(box()).toBeChecked();
    expect(screen.queryByRole('alert')).toBeNull();

    fireEvent.click(box());
    await advance(1);
    expect(saves).toEqual([true, false]);
    expect(box()).toBeChecked();
    expect(screen.getByRole('alert')).toHaveTextContent(`Couldn’t save this setting on ${AGENT.name}`);
  });
});

describe('AgentSettingsDialog open previews', () => {
  const grant = (id: string, port: number, sessionId: string): PreviewGrant =>
    previewGrantSchema.parse({
      id,
      port,
      session_id: sessionId,
      created_at: '2026-12-15T10:00:00Z',
      last_used_at: null,
      expires_at: '2026-12-16T10:00:00Z',
    });
  const OF_LIVE_SESSION = grant('g-live', 3000, 's-live');
  const OF_CLOSED_SESSION = grant('g-orphan', 5173, 's-closed');
  const LIVE_SESSION = {
    session_id: 's-live',
    state: 'running',
    created_at: '2026-12-15T09:00:00Z',
    kind: 'claude',
    title: 'Fix the header',
  };

  /** The dialog with its list read: the capability, then the settings, then the previews. */
  const show = async () => {
    render(dialog(AGENT));
    await advance(1);
    await advance(1);
    await advance(1);
  };
  /** An event of the agent's events channel. */
  const push = async (type: string, payload: unknown) => {
    act(() => {
      applyAgentEvent(client, AGENT.agentId, JSON.stringify({ type, payload }));
    });
    await advance(1);
  };
  const stopButton = (port: number) =>
    screen.queryByRole('button', { name: PREVIEW_TEXT.stopLabel(port) });
  const row = (port: number) => stopButton(port)?.closest('li');

  beforeEach(() => {
    agentApi.version = () => Promise.resolve(WITH_PREVIEWS_SWITCH);
    agentApi.settings = () => Promise.resolve(ALLOWED);
    agentApi.previews = () => Promise.resolve(open([OF_LIVE_SESSION, OF_CLOSED_SESSION]));
  });

  it('stops the preview of a closed session, and keeps the others open', async () => {
    let grants = [OF_LIVE_SESSION, OF_CLOSED_SESSION];
    agentApi.previews = () => Promise.resolve(open(grants));
    agentApi.stopPreview = (grantId) => {
      grants = grants.filter((item) => item.id !== grantId);
      return Promise.resolve();
    };
    markSessionsSynced(AGENT.agentId);
    await show();
    await push('sessions.changed', { sessions: [LIVE_SESSION] });
    expect(row(3000)).toHaveTextContent(LIVE_SESSION.title);
    expect(row(5173)).toHaveTextContent(PREVIEW_TEXT.sessionClosed);

    fireEvent.click(stopButton(5173) as HTMLElement);
    await advance(1);

    expect(grants).toEqual([OF_LIVE_SESSION]);
    expect(stopButton(5173)).toBeNull();
    expect(stopButton(3000)).toBeEnabled();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says that a session is closed only on the list of the connected agent', async () => {
    // A list from before: the session of the preview started after it.
    client.setQueryData(queryKeys.sessions(AGENT.agentId), []);
    await show();
    expect(row(3000)).not.toHaveTextContent(PREVIEW_TEXT.sessionClosed);

    markSessionsSynced(AGENT.agentId);
    await push('sessions.changed', { sessions: [LIVE_SESSION] });

    expect(row(3000)).toHaveTextContent(LIVE_SESSION.title);
    expect(row(5173)).toHaveTextContent(PREVIEW_TEXT.sessionClosed);
  });

  it('follows previews.changed without polling the agent', async () => {
    await show();
    await advance(60_000);
    expect(agentApi.previewReads).toBe(1);

    await push('previews.changed', { enabled: true, reason: null, grants: [OF_LIVE_SESSION] });
    expect(stopButton(5173)).toBeNull();
    expect(stopButton(3000)).toBeInTheDocument();

    await push('previews.changed', { enabled: false, reason: 'previews_off', grants: [] });
    expect(stopButton(3000)).toBeNull();
    expect(agentApi.previewReads).toBe(1);
  });

  it.each([
    ['secure_channel_required', 403, PREVIEW_TEXT.secureFirstSetting],
    ['internal', 500, PREVIEW_TEXT.stopFailed(5173)],
    // Closed already, from another device or by its time limit.
    ['grant_not_found', 404, null],
  ])('explains a Stop refused with %s', async (code, status, text) => {
    agentApi.stopPreview = () =>
      Promise.reject(toApiError(new Response(null, { status }), { detail: { code, message: 'No.' } }));
    await show();

    fireEvent.click(stopButton(5173) as HTMLElement);
    await advance(1);

    expect(screen.queryByRole('alert')?.textContent ?? null).toBe(text);
    expect(stopButton(5173)).toBeEnabled();

    // The error goes with its preview: a Stop whose answer was lost still closed it.
    await push('previews.changed', { enabled: true, reason: null, grants: [OF_LIVE_SESSION] });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it.each([
    ['secure_channel_required', []],
    ['internal', [PREVIEW_TEXT.allowSaveFailed(AGENT.name), PREVIEW_TEXT.stopFailed(5173)]],
  ])('keeps after this device is encrypted, of the refusals with %s: %j', async (code, kept) => {
    const refuse = () =>
      Promise.reject(toApiError(new Response(null, { status: 403 }), { detail: { code, message: 'No.' } }));
    agentApi.allowPreviews = refuse;
    agentApi.stopPreview = refuse;
    await show();
    fireEvent.click(screen.getByRole('checkbox', { name: PREVIEW_TEXT.allowLabel }));
    fireEvent.click(stopButton(5173) as HTMLElement);
    await advance(1);
    expect(screen.getAllByRole('alert')).toHaveLength(2);

    act(() => {
      useSecureChannelStore.setState({
        keys: 'ready',
        pinned: new Map([[AGENT.agentId, 'fingerprint']]),
      });
    });

    expect(screen.queryAllByRole('alert').map((alert) => alert.textContent)).toEqual(kept);
  });
});
