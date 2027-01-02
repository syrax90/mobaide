import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../../api/agentRepository';
import { toApiError } from '../../api/errors';
import { PreviewLinkContext } from '../../previews/previewLinkContext';
import { PREVIEW_TEXT } from '../../previews/previewText';
import { agentVersionSchema, type AgentVersionInfo } from '../../protocol/dto/agentVersion';
import type {
  PreviewGrant,
  PreviewLaunchResponse,
  PreviewsResponse,
} from '../../protocol/dto/previews';
import { applyAgentEvent, refreshOnAgentEventsConnect } from '../../realtime/queryBridge';
import { BLOCKED_DETAIL } from '../../securechannel/refusals';
import { useSecureChannelStore } from '../../securechannel/runtime';
import { PreviewAwareLink } from './PreviewAwareLink';
import { usePreviewEntry } from './usePreviewEntry';

vi.mock('../../realtime/useAgentEvents', () => ({
  useAgentEvents: () => undefined,
}));

/** The relay's and the agent's answers, and how often each was asked. */
const fakes = vi.hoisted(
  (): {
    relayPreview: boolean;
    strictMode: boolean;
    version: () => Promise<AgentVersionInfo>;
    previews: () => Promise<PreviewsResponse>;
    create: () => Promise<PreviewGrant>;
    launch: () => Promise<PreviewLaunchResponse>;
    stop: () => Promise<void>;
    probes: number;
    reads: number;
    creates: number[];
  } => ({
    relayPreview: true,
    strictMode: false,
    version: () => Promise.reject(new Error('set by each test')),
    previews: () => Promise.reject(new Error('set by each test')),
    create: () => Promise.reject(new Error('set by each test')),
    launch: () => Promise.reject(new Error('set by each test')),
    stop: () => Promise.reject(new Error('set by each test')),
    probes: 0,
    reads: 0,
    creates: [],
  }),
);

vi.mock('../../api/bootstrap', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/bootstrap')>()),
  fetchServerInfo: () =>
    Promise.resolve({
      serverVersion: '1.0.0',
      protocolVersions: [8],
      minClientVersion: 6,
      googleClientId: null,
      appleWebClientId: null,
      preview: fakes.relayPreview,
    }),
}));

vi.mock('../../api/agentRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/agentRepository')>()),
  listAgents: (): Promise<Agent[]> => Promise.resolve([{ ...AGENT, strictMode: fakes.strictMode }]),
}));

vi.mock('../../api/agentCapabilities', () => ({
  fetchAgentCapabilities: (): Promise<AgentVersionInfo> => {
    fakes.probes += 1;
    return fakes.version();
  },
}));

vi.mock('../../api/previewRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/previewRepository')>()),
  getPreviews: (): Promise<PreviewsResponse> => {
    fakes.reads += 1;
    return fakes.previews();
  },
  createPreview: (_agentId: string, port: number): Promise<PreviewGrant> => {
    fakes.creates.push(port);
    return fakes.create();
  },
  launchPreview: (): Promise<PreviewLaunchResponse> => fakes.launch(),
  deletePreview: (): Promise<void> => fakes.stop(),
}));

const AGENT: Agent = {
  agentId: 'a1',
  name: 'laptop',
  online: true,
  createdAt: '2026-11-01T00:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: 8,
  supportsDeviceOrders: false,
  strictMode: false,
};

const versionWith = (capabilities: Record<string, unknown>): AgentVersionInfo =>
  agentVersionSchema.parse({
    name: 'mobaide-agent',
    server_version: '1.6.0',
    protocol_versions: [8],
    min_client_version: 1,
    capabilities,
  });
const WITH_PREVIEW = versionWith({ preview: true, agent_settings: { previews: true, previews_strict: true } });
/** Previews, but no way to allow them in strict mode. */
const BEFORE_CONSENT = versionWith({ preview: true });
const OUTDATED = versionWith({ agent_settings: { keep_awake: true } });

/** A grant as the wire sends it. */
const grant = (id: string, port: number) => ({
  id,
  port,
  session_id: 's1',
  created_at: '2026-12-15T10:00:00Z',
  last_used_at: null,
  expires_at: '2026-12-16T10:00:00Z',
});
const GRANT_3000 = grant('g1', 3000);
const GRANT_8080 = grant('g2', 8080);
/** The same grant as the client reads it. */
const decoded = (wire: ReturnType<typeof grant>): PreviewGrant => ({ ...wire, last_used_at: undefined });

const READY: PreviewsResponse = {
  enabled: true,
  reason: undefined,
  grants: [decoded(GRANT_3000)],
  candidates: [{ port: 5173, process_name: 'vite', session_id: 's1' }],
};
const off = (reason: string): PreviewsResponse => ({ enabled: false, reason, grants: [], candidates: [] });

const LAUNCH_URL = 'https://p-abc.preview.example/launch?t=1';
const noAnswer = (): Promise<never> => new Promise<never>(() => undefined);

let client: QueryClient;
/** New tabs the dialog asked the browser for; the browser blocks each one. */
let tabsOpened: number;

/** A session screen: its ⋯ entry, its dialogs, and two chat links. */
function SessionScreen() {
  const entry = usePreviewEntry('a1', 's1');
  return (
    <>
      {entry.menuItem !== null && (
        <button type="button" onClick={entry.menuItem.onSelect}>
          {entry.menuItem.label}
        </button>
      )}
      <PreviewLinkContext.Provider value={entry.onPreviewLink}>
        <PreviewAwareLink href="http://localhost:5173/docs">local link</PreviewAwareLink>
        <PreviewAwareLink href="https://example.com/">remote link</PreviewAwareLink>
      </PreviewLinkContext.Provider>
      {entry.dialog}
    </>
  );
}

const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

async function mountScreen() {
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SessionScreen />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await advance(1);
}

async function openDialog() {
  fireEvent.click(screen.getByRole('button', { name: PREVIEW_TEXT.menu }));
  await advance(1);
}

/** The click on a link went through to the browser (false: a handler took it). */
const clickLink = (name: string): boolean => fireEvent.click(screen.getByRole('link', { name }));

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  fakes.relayPreview = true;
  fakes.strictMode = false;
  fakes.version = () => Promise.resolve(WITH_PREVIEW);
  fakes.previews = () => Promise.resolve(READY);
  fakes.create = () => Promise.resolve({ ...decoded(GRANT_3000), port: 5173 });
  fakes.launch = () => Promise.resolve({ url: LAUNCH_URL, expires_in: 60 });
  fakes.probes = 0;
  fakes.reads = 0;
  fakes.creates = [];
  tabsOpened = 0;
  vi.spyOn(window, 'open').mockImplementation(() => {
    tabsOpened += 1;
    return null;
  });
});

afterEach(() => {
  cleanup();
  client.clear();
  useSecureChannelStore.setState(useSecureChannelStore.getInitialState(), true);
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('the preview entry of a session screen', () => {
  it.each([
    [true, true],
    [false, false],
  ])('shows Preview… in the menu for a relay with capabilities.preview %s: %s', async (relay, shown) => {
    fakes.relayPreview = relay;

    await mountScreen();

    expect(screen.queryByRole('button', { name: PREVIEW_TEXT.menu }) !== null).toBe(shown);
  });

  it.each([
    ['the relay and the agent', true, WITH_PREVIEW, null, true],
    ['a relay without previews', false, WITH_PREVIEW, null, false],
    ['an agent without previews', true, OUTDATED, null, false],
    ['previews off for strict mode', true, WITH_PREVIEW, 'strict_mode', false],
  ])('with %s, a localhost chat link is offered as a preview', async (_label, relay, version, reason, offered) => {
    fakes.relayPreview = relay;
    fakes.version = () => Promise.resolve(version);
    // The agent list never decides: a strict computer can have previews on.
    fakes.strictMode = true;
    await mountScreen();
    await pushPreviews({ enabled: reason === null, reason, grants: [] });

    const wentThrough = clickLink('local link');
    await advance(1);

    expect(wentThrough).toBe(!offered);
    expect(screen.queryByRole('dialog', { name: PREVIEW_TEXT.linkTitle }) !== null).toBe(offered);
  });

  it('offers no preview while this browser has no access to the computer, and offers it by itself after that', async () => {
    fakes.version = () =>
      Promise.reject(
        toApiError(new Response(null, { status: 503 }), { detail: BLOCKED_DETAIL.notEnrolled }),
      );
    useSecureChannelStore.setState({ keys: 'ready' });
    await mountScreen();
    const entry = () => screen.queryByRole('button', { name: PREVIEW_TEXT.menu });
    expect(entry()).toBeNull();
    expect(clickLink('local link')).toBe(true);

    // The approval pins the computer, and its events channel opens.
    fakes.version = () => Promise.resolve(WITH_PREVIEW);
    act(() => {
      useSecureChannelStore.setState({ pinned: new Map([['a1', 'fingerprint']]) });
      refreshOnAgentEventsConnect(client, 'a1');
    });
    await advance(1);
    expect(clickLink('local link')).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await openDialog();
    expect(screen.getByRole('button', { name: 'Open port 5173' })).toBeInTheDocument();

    // The computer removed this browser: the notice of the screen takes over.
    act(() => {
      useSecureChannelStore.setState({ notEnrolled: new Set(['a1']) });
    });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(entry()).toBeNull();

    act(() => {
      useSecureChannelStore.setState({ notEnrolled: new Set() });
    });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(entry()).toBeInTheDocument();
  });

  it('leaves a link that is not a loopback dev server to the browser', async () => {
    await mountScreen();

    const wentThrough = clickLink('remote link');
    await advance(1);

    expect(wentThrough).toBe(true);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('PreviewDialog', () => {
  it.each([
    [
      'an agent probe that has not answered',
      () => {
        fakes.version = noAnswer;
      },
      PREVIEW_TEXT.checking,
      false,
    ],
    [
      'an agent without capabilities.preview',
      () => {
        fakes.version = () => Promise.resolve(OUTDATED);
      },
      PREVIEW_TEXT.outdated,
      false,
    ],
    [
      'previews turned off on the computer',
      () => {
        fakes.previews = () => Promise.resolve(off('previews_off'));
      },
      PREVIEW_TEXT.off,
      true,
    ],
    [
      'previews off for strict mode',
      () => {
        fakes.previews = () => Promise.resolve(off('strict_mode'));
      },
      PREVIEW_TEXT.strictOptIn,
      false,
    ],
    [
      'strict mode on an agent from before the consent',
      () => {
        fakes.version = () => Promise.resolve(BEFORE_CONSENT);
        fakes.previews = () => Promise.resolve(off('strict_mode'));
      },
      PREVIEW_TEXT.strict,
      false,
    ],
    [
      'a relay the agent found without previews',
      () => {
        fakes.previews = () => Promise.resolve(off('relay_unsupported'));
      },
      PREVIEW_TEXT.relayUnsupported,
      false,
    ],
    [
      'an off reason this client does not know',
      () => {
        fakes.previews = () => Promise.resolve(off('maintenance'));
      },
      PREVIEW_TEXT.relayUnsupported,
      false,
    ],
  ])('shows the right state for %s', async (_label, arrange, text, settingsAction) => {
    arrange();
    await mountScreen();

    await openDialog();

    expect(screen.getByRole('status')).toHaveTextContent(text);
    expect(screen.queryByRole('button', { name: 'Open port 5173' })).toBeNull();
    expect(screen.queryByRole('button', { name: PREVIEW_TEXT.offAction }) !== null).toBe(settingsAction);
  });

  it('opens the agent settings from the "off" state', async () => {
    fakes.previews = () => Promise.resolve(off('previews_off'));
    await mountScreen();
    await openDialog();

    fireEvent.click(screen.getByRole('button', { name: PREVIEW_TEXT.offAction }));
    await advance(1);

    expect(screen.queryByRole('dialog', { name: PREVIEW_TEXT.title })).toBeNull();
    expect(screen.getByRole('dialog', { name: `Settings · ${AGENT.name}` })).toBeInTheDocument();
  });

  it('probes the agent again on Try again after a failed probe, and reaches the lists', async () => {
    fakes.version = () => Promise.reject(new TypeError('Failed to fetch'));
    await mountScreen();
    await openDialog();
    expect(screen.getByRole('alert')).toHaveTextContent(PREVIEW_TEXT.unreachable);

    fakes.version = () => Promise.resolve(WITH_PREVIEW);
    const probes = fakes.probes;
    fireEvent.click(screen.getByRole('button', { name: PREVIEW_TEXT.retry }));
    await advance(1);

    expect(fakes.probes).toBe(probes + 1);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('button', { name: 'Open port 5173' })).toBeInTheDocument();
  });

  it("shows the session's ports and the agent's grants, and follows previews.changed", async () => {
    await mountScreen();
    await openDialog();
    expect(screen.getByRole('button', { name: 'Open port 5173' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stop the preview of port 3000' })).toBeInTheDocument();

    await pushGrants([GRANT_3000, GRANT_8080]);
    expect(screen.getByRole('button', { name: 'Stop the preview of port 8080' })).toBeInTheDocument();

    await pushGrants([GRANT_8080]);
    expect(screen.queryByRole('button', { name: 'Stop the preview of port 3000' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Stop the preview of port 8080' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open port 5173' })).toBeInTheDocument();
  });

  it('shows the grants of a previews.changed that arrived while the first read was in flight', async () => {
    let respond: (value: PreviewsResponse) => void = () => undefined;
    fakes.previews = () =>
      new Promise<PreviewsResponse>((resolve) => {
        respond = resolve;
      });
    await mountScreen();
    await openDialog();
    expect(screen.getByRole('status')).toHaveTextContent(PREVIEW_TEXT.checking);
    const firstRead = respond;

    // The grant opened on another device after the agent read the list for the first GET.
    fakes.previews = () =>
      Promise.resolve({ ...READY, grants: [decoded(GRANT_3000), decoded(GRANT_8080)] });
    await pushGrants([GRANT_3000, GRANT_8080]);
    // The first GET answers late, with the list from before the event.
    firstRead(READY);
    await advance(1);

    expect(screen.queryByText(PREVIEW_TEXT.checking)).toBeNull();
    expect(screen.getByRole('button', { name: 'Stop the preview of port 8080' })).toBeInTheDocument();
  });

  it('refuses a port outside 1024-65535 before any call', async () => {
    await mountScreen();
    await openDialog();
    const field = screen.getByRole('textbox', { name: PREVIEW_TEXT.anotherPort });
    const submit = () => {
      fireEvent.submit(field.closest('form') as HTMLFormElement);
    };

    for (const text of ['80', '1023', '65536', 'abc', '']) {
      fireEvent.change(field, { target: { value: text } });
      submit();
      await advance(1);
      expect.soft(screen.getByRole('alert'), JSON.stringify(text)).toHaveTextContent(PREVIEW_TEXT.portOutOfRange);
    }
    expect(fakes.creates).toEqual([]);
    expect(tabsOpened).toBe(0);

    fireEvent.change(field, { target: { value: ' 8080 ' } });
    submit();
    await advance(1);

    expect(fakes.creates).toEqual([8080]);
  });

  it.each([
    ['no_listener', 'Nothing listens.', 'Nothing listens on port 5173.'],
    ['brand_new_refusal', 'The relay is busy right now.', 'The relay is busy right now.'],
  ])('shows the refusal %s of an Open', async (code, message, shown) => {
    fakes.create = () =>
      Promise.reject(toApiError(new Response(null, { status: 409 }), { detail: { code, message } }));
    await mountScreen();
    await openDialog();

    fireEvent.click(screen.getByRole('button', { name: 'Open port 5173' }));
    await advance(1);

    expect(screen.getByRole('alert')).toHaveTextContent(shown);
  });

  it('shows one refusal at a time when a Stop fails after a failed Open', async () => {
    const refuse = (code: string) => () =>
      Promise.reject(
        toApiError(new Response(null, { status: 409 }), { detail: { code, message: 'Refused.' } }),
      );
    fakes.create = refuse('no_listener');
    fakes.stop = refuse('internal');
    await mountScreen();
    await openDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Open port 5173' }));
    await advance(1);

    fireEvent.click(screen.getByRole('button', { name: 'Stop the preview of port 3000' }));
    await advance(1);

    expect(screen.getByRole('alert')).toHaveTextContent(PREVIEW_TEXT.stopFailed(3000));
  });

  it.each([
    ['a preview that is closed already', 'grant_not_found', null],
    ['any other refusal', 'internal', PREVIEW_TEXT.stopFailed(3000)],
  ])('shows for a Stop of %s: %s', async (_label, code, text) => {
    fakes.stop = () =>
      Promise.reject(toApiError(new Response(null, { status: 404 }), { detail: { code, message: 'No.' } }));
    await mountScreen();
    await openDialog();

    fireEvent.click(screen.getByRole('button', { name: PREVIEW_TEXT.stopLabel(3000) }));
    await advance(1);

    expect(screen.queryByRole('alert')?.textContent ?? null).toBe(text);
  });

  it('offers the launch link to click when the browser blocked the new tab', async () => {
    await mountScreen();
    await openDialog();

    fireEvent.click(screen.getByRole('button', { name: 'Open port 5173' }));
    await advance(1);

    expect(screen.getByRole('link', { name: PREVIEW_TEXT.blockedLink })).toHaveAttribute('href', LAUNCH_URL);
  });

  it('reads the ports every 5 s while it is open, and stops when it closes', async () => {
    await mountScreen();
    await openDialog();
    const reads = fakes.reads;

    await advance(15_000);
    expect(fakes.reads).toBe(reads + 3);

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await advance(60_000);
    expect(fakes.reads).toBe(reads + 3);
  });

  it('asks the agent again after an "update" answer, but not after a yes', async () => {
    fakes.version = () => Promise.resolve(OUTDATED);
    await mountScreen();
    await openDialog();
    expect(screen.getByRole('status')).toHaveTextContent(PREVIEW_TEXT.outdated);
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await advance(1);

    // The user updates the agent and opens the dialog again a minute later.
    fakes.version = () => Promise.resolve(WITH_PREVIEW);
    await advance(60_000);
    await openDialog();
    expect(screen.getByRole('button', { name: 'Open port 5173' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await advance(1);

    const probes = fakes.probes;
    await advance(60_000);
    await openDialog();
    expect(fakes.probes).toBe(probes);
  });
});

/** `previews.changed` from the agent events channel, as the session screen receives it. */
async function pushPreviews(payload: { enabled: boolean; reason: string | null; grants: unknown[] }) {
  act(() => {
    applyAgentEvent(client, 'a1', JSON.stringify({ type: 'previews.changed', payload }));
  });
  await advance(1);
}

const pushGrants = (grants: unknown[]) => pushPreviews({ enabled: true, reason: null, grants });
