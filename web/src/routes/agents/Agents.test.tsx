import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation, type Location } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../test/localStorageStub';
import type { Agent } from '../../api/agentRepository';
import {
  decodePairingFragment,
  encodePairingFragment,
} from '../../protocol/pairingPayload';
import { MALFORMED_PAYLOAD_MESSAGE } from '../pair/pairCopy';

const api = vi.hoisted((): {
  agents: Agent[];
  /** The arguments of each delete, so that a flag beside the ID would show. */
  deletes: unknown[][];
  deleteError: Error | null;
} => ({
  agents: [],
  deletes: [],
  deleteError: null,
}));

const seams = vi.hoisted((): { clearedTokens: string[]; disconnected: string[] } => ({
  clearedTokens: [],
  disconnected: [],
}));

vi.mock('../../api/agentRepository', () => ({
  listAgents: () => Promise.resolve(api.agents),
  deleteAgent: (...args: unknown[]) => {
    api.deletes.push(args);
    const failure = api.deleteError;
    if (failure !== null) return Promise.reject(failure);
    return Promise.resolve();
  },
}));

// The two side effects an unpair must get exactly right, as recording seams.
vi.mock('../../auth/agentTokens', () => ({
  clearAgentToken: (agentId: string) => {
    seams.clearedTokens.push(agentId);
  },
}));

vi.mock('../../realtime', () => ({
  disconnectAgentEvents: (agentId: string) => {
    seams.disconnected.push(agentId);
  },
}));

// Before any persisted store is imported.
stubLocalStorage();

const { useLastSessionStore } = await import('../../stores/lastSessionStore');
const { useSelectedAgentStore } = await import('../../stores/selectedAgentStore');
// Left real rather than mocked: the bucket it deletes lives in the stubbed
// storage above, so the assertion can be the storage state itself.
const { noteRecentPath, readRecentPaths } = await import('../../stores/recentPaths');
const { Agents } = await import('./Agents');

const agent = (agentId: string, name: string): Agent => ({
  agentId,
  name,
  online: true,
  createdAt: '2026-08-04T10:00:00Z',
  lastSeenAt: null,
  agentVersion: '0.9.9',
  agentProtocolVersion: 7,
  supportsDeviceOrders: false,
  strictMode: false,
});

let client: QueryClient;

/**
 * Where the router ended up. The guide's paste box pairs by *navigating* to
 * `/pair#<fragment>`, so the destination — path and fragment both — is the
 * assertion, and `MemoryRouter` exposes it nowhere else.
 */
let location: Location | null = null;

function LocationProbe() {
  location = useLocation();
  return null;
}

const currentLocation = (): Location | null => location;

function renderAgents() {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/agents']}>
        <Agents />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** Fill the guide's paste box and submit it. */
function paste(text: string) {
  fireEvent.change(screen.getByLabelText('Pairing code or link'), {
    target: { value: text },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Pair' }));
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.agents = [agent('agent-1', 'Workstation'), agent('agent-2', 'Laptop')];
  api.deletes.length = 0;
  api.deleteError = null;
  seams.clearedTokens.length = 0;
  seams.disconnected.length = 0;
  useSelectedAgentStore.setState({ selectedAgentId: null });
  useLastSessionStore.setState({ lastUsedSessionIds: {} });
  location = null;
});

afterEach(() => {
  cleanup();
  client.clear();
  localStorage.clear();
});

describe('Agents add', () => {
  it('leads to the page with the link and the paste box, and offers no manual credentials', async () => {
    renderAgents();
    await screen.findByText('Workstation');

    expect(screen.getByRole('link', { name: 'Add an agent' })).toHaveAttribute('href', '/pair');
    expect(screen.queryByRole('button', { name: /add manually/i })).toBeNull();
    expect(screen.queryByText(/token/i)).toBeNull();
  });
});

describe('Agents pair again', () => {
  it('names the command at the computer and leads to the box for its code', async () => {
    renderAgents();
    const row = (await screen.findByText('Workstation')).closest('li') as HTMLElement;

    fireEvent.click(within(row).getByRole('button', { name: 'Pair again' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('mobaide-agent re-pair')).toBeInTheDocument();
    expect(within(dialog).getByRole('link', { name: 'Enter the code' })).toHaveAttribute(
      'href',
      '/pair',
    );
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('Agents remove', () => {
  /** Open the confirmation for one agent's row; returns the dialog. */
  const openRemoveFor = async (name: string): Promise<HTMLElement> => {
    const row = (await screen.findByText(name)).closest('li') as HTMLElement;
    fireEvent.click(within(row).getByRole('button', { name: 'Remove' }));
    return screen.findByRole('alertdialog');
  };

  const confirmRemove = (dialog: HTMLElement) => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove' }));
  };

  it('clears the token of the removed agent and no other', async () => {
    // `clearAgentToken(id)`, never `sessionStore.agentDisconnect()` — that one
    // drops every agent's tokens and would sign the browser out of the agents
    // it still owns.
    renderAgents();

    confirmRemove(await openRemoveFor('Workstation'));

    await waitFor(() => {
      expect(seams.clearedTokens).toEqual(['agent-1']);
    });
    expect(api.deletes).toEqual([['agent-1']]);
    expect(seams.disconnected).toEqual(['agent-1']);
  });

  it('drops the removed agent recent paths and keeps every other agent list', async () => {
    // The bucket is keyed by agent id, so leaving it behind would resurrect a
    // dead machine's directories for whoever next pairs into that id.
    noteRecentPath('agent-1', '/srv/one');
    noteRecentPath('agent-2', '/srv/two');
    renderAgents();

    confirmRemove(await openRemoveFor('Workstation'));

    await waitFor(() => {
      expect(readRecentPaths('agent-1')).toEqual([]);
    });
    expect(readRecentPaths('agent-2')).toEqual(['/srv/two']);
  });

  it('unsticks the sessions list when it pointed at the removed agent', async () => {
    useSelectedAgentStore.setState({ selectedAgentId: 'agent-1' });
    renderAgents();

    confirmRemove(await openRemoveFor('Workstation'));

    await waitFor(() => {
      expect(useSelectedAgentStore.getState().selectedAgentId).toBeNull();
    });
  });

  it('offers no remote uninstall and names the command, also for an online computer', async () => {
    renderAgents();
    const dialog = await openRemoveFor('Workstation');

    expect(within(dialog).queryByRole('checkbox')).toBeNull();
    expect(dialog).toHaveTextContent('Mobaide stays installed on the computer.');
    expect(within(dialog).getByText('mobaide-agent uninstall')).toBeInTheDocument();
    confirmRemove(dialog);

    await waitFor(() => {
      expect(api.deletes).toEqual([['agent-1']]);
    });
  });

  it('does not touch anything until the confirmation is accepted', async () => {
    renderAgents();
    const dialog = await openRemoveFor('Workstation');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));

    expect(api.deletes).toEqual([]);
    expect(seams.clearedTokens).toEqual([]);
  });

  it('leaves the local state alone when the delete request fails', async () => {
    // A failed delete means the agent still exists on the relay; dropping its
    // token or its recents here would strand a browser that can still reach it,
    // which is what pins every cleanup to the success path.
    const { ApiError } = await import('../../api/errors');
    api.deleteError = new ApiError({
      status: 500,
      message: 'boom',
      code: null,
      retryAfterSeconds: null,
      detail: 'boom',
    });
    noteRecentPath('agent-1', '/srv/one');
    renderAgents();

    confirmRemove(await openRemoveFor('Workstation'));

    await waitFor(() => {
      expect(api.deletes).toEqual([['agent-1']]);
    });
    expect(seams.clearedTokens).toEqual([]);
    expect(seams.disconnected).toEqual([]);
    expect(readRecentPaths('agent-1')).toEqual(['/srv/one']);
  });
});

describe('Agents setup guide', () => {
  const renderEmpty = async () => {
    api.agents = [];
    renderAgents();
    await screen.findByRole('heading', { name: 'No agents yet' });
  };

  it('leads with the install command and show-qr, and then the paste box', async () => {
    await renderEmpty();

    expect(screen.getAllByRole('heading', { level: 3 }).map((step) => step.textContent)).toEqual([
      'Step 1: Install the agent on your computer',
      'Step 2: Show the pairing code',
      'Step 3: Paste the link or the code',
    ]);
    expect(screen.getByText('mobaide-agent show-qr')).toBeInTheDocument();
    expect(screen.getByLabelText('Pairing code or link')).toBeInTheDocument();
    expect(screen.queryByText(/type a code|token/i)).toBeNull();
  });

  it('hands a pasted payload to /pair as the fragment the agent would print', async () => {
    // Navigating rather than pairing here: `/pair` owns the confirm → claim →
    // wait machine and the trust-pin ordering its tests pin.
    await renderEmpty();
    paste(`MOBA1|https://relay.test|nonce-abc|${'f'.repeat(64)}|1900000000`);

    await waitFor(() => {
      expect(currentLocation()?.pathname).toBe('/pair');
    });
    expect(decodePairingFragment(currentLocation()?.hash ?? '')).toBe(
      `MOBA1|https://relay.test|nonce-abc|${'f'.repeat(64)}|1900000000`,
    );
  });

  it('accepts the printed link as readily as the payload', async () => {
    // Both land on clipboards — the agent prints them on adjacent lines.
    const payload = `MOBA1|https://relay.test|nonce-abc|${'f'.repeat(64)}|1900000000`;
    await renderEmpty();
    paste(`https://app.mobaide.com/pair#${encodePairingFragment(payload)}`);

    await waitFor(() => {
      expect(currentLocation()?.pathname).toBe('/pair');
    });
    expect(decodePairingFragment(currentLocation()?.hash ?? '')).toBe(payload);
  });

  it('refuses to navigate on input that is not a pairing code', async () => {
    await renderEmpty();
    paste('just some words');

    expect(await screen.findByText(MALFORMED_PAYLOAD_MESSAGE)).toBeInTheDocument();
    expect(currentLocation()?.pathname).toBe('/agents');
  });

});