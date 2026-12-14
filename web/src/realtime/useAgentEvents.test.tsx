import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../test/localStorageStub';

/** The registry with the sockets taken out: the open channels, and each teardown. */
const registry = vi.hoisted(() => ({
  open: new Set<string>(),
  disconnects: [] as string[],
}));

vi.mock('./channelRegistry', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./channelRegistry')>()),
  connectAgentEvents: (_client: unknown, agentId: string) => {
    registry.open.add(agentId);
  },
  disconnectAgentEvents: (agentId: string) => {
    registry.open.delete(agentId);
    registry.disconnects.push(agentId);
  },
}));

stubLocalStorage();

const { useSessionStore } = await import('../auth/sessionStore');
const { useAgentEvents } = await import('./useAgentEvents');

const client = new QueryClient();

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

/** One mounted screen that needs `agentId`'s channel. */
function own(agentId: string) {
  return renderHook(
    ({ id }: { id: string }) => {
      useAgentEvents(id);
    },
    { wrapper, initialProps: { id: agentId } },
  );
}

const open = () => [...registry.open].sort();

beforeEach(() => {
  useSessionStore.setState({ authState: { kind: 'fullyConnected' } });
});

afterEach(() => {
  // Every owner lets go before the fake is cleared, so the hook's counts start
  // from nothing in the next test.
  cleanup();
  registry.open.clear();
  registry.disconnects.length = 0;
  useSessionStore.setState({ authState: { kind: 'unauthenticated' } });
});

describe('useAgentEvents ownership', () => {
  it('keeps a shared channel open until its last owner lets go', () => {
    const panel = own('a1');
    const terminal = own('a1');

    panel.unmount();
    expect(open()).toEqual(['a1']);
    expect(registry.disconnects).toEqual([]);

    terminal.unmount();
    expect(open()).toEqual([]);
    expect(registry.disconnects).toEqual(['a1']);
  });

  it('hands a shared channel over when a screen moves to another agent', () => {
    // The session route keeps every online agent's channel open for the
    // sessions panel, so switching the route from a1 to a2 must not tear a1's
    // list down under it.
    const keepAliveA1 = own('a1');
    own('a2');
    const route = own('a1');

    route.rerender({ id: 'a2' });

    expect(open()).toEqual(['a1', 'a2']);
    expect(registry.disconnects).toEqual([]);

    // The route no longer counts as an a1 owner.
    keepAliveA1.unmount();
    expect(registry.disconnects).toEqual(['a1']);
  });

  it('counts owners afresh after a sign-out and sign-in', () => {
    const panel = own('a1');
    const terminal = own('a1');

    act(() => {
      useSessionStore.setState({ authState: { kind: 'unauthenticated' } });
    });
    expect(registry.disconnects).toEqual(['a1']);
    act(() => {
      useSessionStore.setState({ authState: { kind: 'fullyConnected' } });
    });
    expect(open()).toEqual(['a1']);

    // Signed out, neither took ownership: two owners again, not more or fewer.
    panel.unmount();
    expect(open()).toEqual(['a1']);
    terminal.unmount();
    expect(open()).toEqual([]);
    expect(registry.disconnects).toEqual(['a1', 'a1']);
  });
});
