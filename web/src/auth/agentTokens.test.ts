import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage, stubWebStorage } from '../test/localStorageStub';

/** A relay that accepts the mint POST and never answers, like a stalled connection. */
const mintRequests = vi.hoisted(() => [] as { signal?: AbortSignal }[]);

vi.mock('../api/clients', () => ({
  relayClient: {
    POST: (_path: string, init: { signal?: AbortSignal }) => {
      mintRequests.push(init);
      return new Promise((_resolve, reject) => {
        // What `fetch` does with an aborted signal: reject with its reason.
        init.signal?.addEventListener('abort', () => {
          reject(init.signal?.reason as Error);
        });
      });
    },
  },
}));

// Before any persisted store is imported.
stubLocalStorage();
stubWebStorage('sessionStorage');

const { clearAgentToken, clearAgentTokens, ensureAgentToken, getAgentToken } = await import(
  './agentTokens'
);
const { adoptSession, resetSessionTransport } = await import('./sessionTransport');
const { resetSingleFlight } = await import('./singleFlight');
const { REFRESH_TIMEOUT_MS } = await import('./userSessionApi');

const STORAGE_KEY = 'mobaide-agent-tokens';

function pair(agentId: string) {
  return { accessToken: `access-${agentId}`, refreshToken: `refresh-${agentId}` };
}

/** Seed through storage alone, the way a peer tab's rotation arrives. */
function seed(...agentIds: string[]): void {
  const map = Object.fromEntries(agentIds.map((agentId) => [agentId, pair(agentId)]));
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(map));
}

function storedAgentIds(): string[] {
  const raw = window.localStorage.getItem(STORAGE_KEY);
  if (raw === null) return [];
  const parsed: unknown = JSON.parse(raw);
  return Object.keys(parsed as Record<string, unknown>);
}

beforeEach(() => {
  clearAgentTokens();
});

describe('clearAgentToken', () => {
  it('drops one agent pair and leaves every other agent connected', () => {
    // The close policy calls this per agent on a 4001/4003; taking the whole map
    // down would sign every other agent's channel out of its credential.
    seed('a1', 'a2');

    clearAgentToken('a1');

    expect(getAgentToken('a1')).toBeNull();
    expect(getAgentToken('a2')).toBe('access-a2');
    expect(storedAgentIds()).toEqual(['a2']);
  });

  it('leaves the cache untouched for an agent it never held', () => {
    seed('a1');

    clearAgentToken('unknown-agent');

    expect(getAgentToken('a1')).toBe('access-a1');
  });
});

describe('cross-tab deletion', () => {
  it('does not resurrect a pair a peer tab deleted from shared storage', () => {
    // Storage is the shared surface. Memory used to gap-fill any key missing
    // from it, so a revoked credential came straight back — and a
    // mobile_access JWT minted while its TTL was 0 has no `exp`, so nothing
    // would ever rotate it away again.
    seed('a1', 'a2');
    // A write in this tab, which is what populates its in-memory mirror.
    clearAgentToken('a2');
    expect(getAgentToken('a1')).toBe('access-a1');

    // The peer tab's delete, landing in storage behind this tab's back.
    seed();

    expect(getAgentToken('a1')).toBeNull();
  });
});

describe('ensureAgentToken mint deadline', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    // `AbortSignal.timeout` runs on the runtime's own timer, which fake timers
    // do not reach; this one keeps the same contract on the faked clock.
    vi.spyOn(AbortSignal, 'timeout').mockImplementation((ms) => {
      const controller = new AbortController();
      setTimeout(() => {
        controller.abort(new DOMException('signal timed out', 'TimeoutError'));
      }, ms);
      return controller.signal;
    });
    mintRequests.length = 0;
    resetSingleFlight();
    adoptSession({
      accessToken: 'user-jwt',
      userId: 'user-1',
      email: 'user@example.com',
      role: 'viewer',
      scheduledDeletionAt: null,
    });
  });

  afterEach(() => {
    resetSessionTransport();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('settles a mint the relay never answers once the deadline passes', async () => {
    // Unbounded, the stalled POST held the single-flight slot (and the
    // cross-tab Web Lock) for good, so the computer stayed "connecting".
    let outcome: string | null = null;
    void ensureAgentToken('a1').then(
      () => (outcome = 'resolved'),
      (error: unknown) => (outcome = (error as DOMException).name),
    );

    await vi.advanceTimersByTimeAsync(REFRESH_TIMEOUT_MS - 1);
    expect(outcome).toBeNull();

    await vi.advanceTimersByTimeAsync(1);
    expect(outcome).toBe('TimeoutError');
    expect(getAgentToken('a1')).toBeNull();
  });

  it('starts a new mint on the next call after a timed-out one', async () => {
    const first = ensureAgentToken('a1');
    const settled = expect(first).rejects.toMatchObject({ name: 'TimeoutError' });
    // A caller arriving while the stalled mint is in flight joins it.
    void ensureAgentToken('a1').catch(() => undefined);
    await vi.advanceTimersByTimeAsync(0);
    expect(mintRequests).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(REFRESH_TIMEOUT_MS);
    await settled;

    void ensureAgentToken('a1').catch(() => undefined);
    await vi.advanceTimersByTimeAsync(0);
    expect(mintRequests).toHaveLength(2);
    expect(mintRequests[1]?.signal?.aborted).toBe(false);
  });
});

describe('when storage refuses writes', () => {
  it('keeps a deletion that only memory could record', () => {
    // Safari-style "reads work, writes throw": the delete lands in memory, and
    // merging stale storage back over it would resurrect the credential.
    // Kept last in the file: once a write throws, the module latches storage as
    // unusable for the rest of the module's life, and Vitest's per-file
    // isolation is what contains that.
    seed('a1', 'a2');
    vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });

    clearAgentToken('a1');

    expect(getAgentToken('a1')).toBeNull();
    expect(getAgentToken('a2')).toBe('access-a2');
  });
});
