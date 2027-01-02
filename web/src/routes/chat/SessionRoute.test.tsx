import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../../api/agentRepository';
import { queryKeys } from '../../lib/queryKeys';
import { stubLocalStorage } from '../../test/localStorageStub';

const seams = vi.hoisted((): { reconnected: string[]; agents: Agent[] } => ({
  reconnected: [],
  agents: [],
}));

vi.mock('../../realtime', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../realtime')>()),
  forceReconnectAgentEvents: (agentId: string) => {
    seams.reconnected.push(agentId);
  },
}));

vi.mock('../../api/agentRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/agentRepository')>()),
  listAgents: () => Promise.resolve(seams.agents),
}));

// Before any persisted store is imported.
stubLocalStorage();

const { ENCRYPTION_COPY } = await import('../../securechannel/encryptionCopy');
const { useSecureChannelStore } = await import('../../securechannel/runtime');
const { useConnectionStore } = await import('../../realtime');
const { agentEventsChannelName } = await import('../../realtime/channels');
const { claimAutoResumeAttempt, resetAutoResumeAttempts } = await import('../sessions/autoResume');
const { SessionRoute } = await import('./SessionRoute');

const agent = (agentId: string): Agent => ({
  agentId,
  name: agentId,
  online: true,
  createdAt: '2026-12-01T10:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: 8,
  supportsUninstall: false,
  supportsDeviceOrders: false,
  strictMode: false,
});

function renderSessionRoute(client = new QueryClient()) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/agents/a1/sessions/s1']}>
        <Routes>
          <Route path="/agents/:agentId/sessions/:sessionId" element={<SessionRoute />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function stopAgentChannel() {
  useConnectionStore.getState().setChannelState(agentEventsChannelName('a1'), {
    status: 'stopped',
    attempt: 0,
    lastCloseCode: null,
  });
}

afterEach(() => {
  cleanup();
  resetAutoResumeAttempts();
  useSecureChannelStore.setState(useSecureChannelStore.getInitialState(), true);
  useConnectionStore.setState({ channels: {} });
  seams.reconnected.length = 0;
  seams.agents = [];
});

describe('SessionRoute', () => {
  // A computer that the secure channel blocks never connects and never sends
  // its session list, so a fresh load of a session link waits forever.
  it('shows why the computer is blocked in place of "connecting"', () => {
    useSecureChannelStore.setState({ keys: 'ready', pinned: new Map([['a1', 'fingerprint']]) });
    renderSessionRoute();
    expect(screen.getByRole('status')).toBeInTheDocument();

    act(() => {
      useSecureChannelStore.setState({ notEnrolled: new Set(['a1']) });
    });

    expect(screen.getByRole('alert')).toHaveTextContent(ENCRYPTION_COPY.removed);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  // A channel that gave up never tries again by itself, so "connecting" would
  // be a promise that nothing keeps.
  it('re-arms the computer channel that gave up from a Reconnect button', async () => {
    seams.agents = [agent('a1')];
    stopAgentChannel();
    const client = new QueryClient();
    renderSessionRoute(client);
    // The computer is still in the account once the list arrives.
    await waitFor(() => {
      expect(client.getQueryState(queryKeys.agents())?.status).toBe('success');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Reconnect' }));

    expect(seams.reconnected).toEqual(['a1']);
  });

  // A fresh load of a link to a computer that left the account: no reconnect
  // can ever reach it.
  it('offers no Reconnect for a computer that is not in the account', async () => {
    seams.agents = [agent('a2')];
    stopAgentChannel();
    renderSessionRoute();

    expect(await screen.findByText('This computer is not in your account.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument();
  });

  // After a reload on a session, an attempt left unspent would make the first
  // visit to the session list bounce the user back into a session.
  it('spends the auto-resume attempt of its computer', () => {
    renderSessionRoute();

    expect(claimAutoResumeAttempt('a1')).toBe(false);
  });
});
