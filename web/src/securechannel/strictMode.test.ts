// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useSecureChannelStore } from './runtime';
import {
  PLAINTEXT_RETRY_MS,
  claimPlaintextTry,
  forgetStrictRefusals,
  notePlaintextAnswer,
  noteStrictRefusal,
  useStrictModeStore,
  waitForPlaintextTurn,
} from './strictMode';

/**
 * PROTOCOL.md "Secure channel strict mode", Clients: after the relay says that
 * an agent takes only secure connections, this device tries plaintext to that
 * agent at most once in 30 seconds. A pin or an answer on a plaintext route
 * ends the wait.
 */
const AGENT = 'agent-1';
const T0 = 1_000_000;

const refused = (): ReadonlySet<string> => useStrictModeStore.getState().refused;

afterEach(() => {
  forgetStrictRefusals(null);
  useSecureChannelStore.setState({ pinned: new Map(), pinnedElsewhere: new Set() });
  vi.useRealTimers();
});

describe('the plaintext tries to an agent in strict mode', () => {
  it('lets one try go in each 30 seconds, for that agent only', () => {
    expect(claimPlaintextTry(AGENT, T0)).toBe(0);
    noteStrictRefusal(AGENT, T0);

    expect(claimPlaintextTry(AGENT, T0 + 1)).toBe(PLAINTEXT_RETRY_MS - 1);
    expect(claimPlaintextTry('agent-2', T0 + 1)).toBe(0);
    expect(claimPlaintextTry(AGENT, T0 + PLAINTEXT_RETRY_MS)).toBe(0);
    expect(claimPlaintextTry(AGENT, T0 + PLAINTEXT_RETRY_MS)).toBe(PLAINTEXT_RETRY_MS);
    expect(refused()).toEqual(new Set([AGENT]));
  });

  it('keeps the next turn when the refusal of a claimed try arrives late', () => {
    noteStrictRefusal(AGENT, T0);
    expect(claimPlaintextTry(AGENT, T0 + PLAINTEXT_RETRY_MS)).toBe(0);

    noteStrictRefusal(AGENT, T0 + PLAINTEXT_RETRY_MS + 50);

    expect(claimPlaintextTry(AGENT, T0 + 2 * PLAINTEXT_RETRY_MS)).toBe(0);
  });

  it('ends the wait when the agent answers on a plaintext route', () => {
    noteStrictRefusal(AGENT, T0);

    notePlaintextAnswer(AGENT);

    expect(claimPlaintextTry(AGENT, T0 + 1)).toBe(0);
    expect(refused().size).toBe(0);
  });

  it('ignores the hint of the relay for an agent pinned on this device', () => {
    // A pinned agent never takes the plaintext route: the hint means nothing.
    useSecureChannelStore.setState({ pinned: new Map([[AGENT, 'aaaa bbbb']]) });
    noteStrictRefusal(AGENT, T0);
    useSecureChannelStore.setState({ pinned: new Map(), pinnedElsewhere: new Set([AGENT]) });
    noteStrictRefusal(AGENT, T0);

    expect(claimPlaintextTry(AGENT, T0 + 1)).toBe(0);
    expect(refused().size).toBe(0);
  });

  it('makes a connection wait for its turn and says that it waited', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(T0);
    const slept: number[] = [];
    const sleep = (ms: number): Promise<void> => {
      slept.push(ms);
      vi.setSystemTime(Date.now() + ms);
      return Promise.resolve();
    };

    expect(await waitForPlaintextTurn(AGENT, sleep)).toBe(false);
    noteStrictRefusal(AGENT);
    expect(await waitForPlaintextTurn(AGENT, sleep)).toBe(true);

    expect(slept).toEqual([PLAINTEXT_RETRY_MS]);
  });
});
