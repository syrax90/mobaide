// @vitest-environment node
import { QueryClient, environmentManager } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { listAgents, type Agent } from '../api/agentRepository';
import { queryKeys } from '../lib/queryKeys';
import { useSecureChannelStore } from './runtime';
import {
  PLAINTEXT_RETRY_MS,
  claimPlaintextTry,
  forgetStrictRefusals,
  notePlaintextAnswer,
  noteStrictRefusal,
  onStrictHintChange,
  setStrictModeHints,
  strictHintHolds,
  strictHintHoldsBack,
  useStrictModeStore,
  waitForPlaintextTurn,
  waitForStrictHints,
  watchAgentListForStrictHints,
} from './strictMode';

vi.mock('../api/agentRepository', () => ({ listAgents: vi.fn() }));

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
  setStrictModeHints([]);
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

describe('the strict mode hint of the agent list', () => {
  it('forgets the refusals of an agent whose hint goes before its channels hear of it, and keeps those of another agent', () => {
    setStrictModeHints([AGENT]);
    noteStrictRefusal(AGENT, T0);
    noteStrictRefusal('agent-2', T0);
    const refusedWhenHeard: boolean[] = [];
    const stop = onStrictHintChange((agentId) => {
      refusedWhenHeard.push(refused().has(agentId));
    });

    // The next agent list: the relay says that the agent left strict mode.
    setStrictModeHints([]);
    stop();

    expect(refusedWhenHeard).toEqual([false]);
    expect(refused()).toEqual(new Set(['agent-2']));
    expect(claimPlaintextTry(AGENT, T0 + 1)).toBe(0);
    expect(claimPlaintextTry('agent-2', T0 + 1)).toBe(PLAINTEXT_RETRY_MS - 1);
  });

  const listed = (strictMode: boolean): Agent[] => [{ agentId: AGENT, strictMode } as Agent];

  it('holds back the first plaintext try of a page until the agent list answered, and a pin or a false hint lets it go', async () => {
    let answer: (agents: Agent[]) => void = () => undefined;
    vi.mocked(listAgents)
      .mockResolvedValue(listed(true))
      .mockReturnValueOnce(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
    const client = new QueryClient();
    const stop = watchAgentListForStrictHints(client);

    const firstTry = strictHintHoldsBack(AGENT);
    answer(listed(true));
    const heldByTheList = await firstTry;
    useSecureChannelStore.setState({ pinnedElsewhere: new Set([AGENT]) });
    const withAPin = await strictHintHoldsBack(AGENT);
    useSecureChannelStore.setState({ pinnedElsewhere: new Set() });
    client.setQueryData(queryKeys.agents(), listed(false));
    const afterTheModeChange = await strictHintHoldsBack(AGENT);
    stop();

    expect([heldByTheList, withAPin, afterTheModeChange]).toEqual([true, false, false]);
  });

  it('says that a try waited only while the first agent list had no answer, and reads the hint itself with no wait', async () => {
    let answer: (agents: Agent[]) => void = () => undefined;
    vi.mocked(listAgents)
      .mockResolvedValue(listed(true))
      .mockReturnValueOnce(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
    const stop = watchAgentListForStrictHints(new QueryClient());

    const firstTry = waitForStrictHints();
    const heldBeforeTheList = strictHintHolds(AGENT);
    answer(listed(true));
    const firstTryWaited = await firstTry;
    const laterTryWaited = await waitForStrictHints();
    const heldByTheList = strictHintHolds(AGENT);
    useSecureChannelStore.setState({ pinned: new Map([[AGENT, 'aaaa bbbb']]) });
    const heldWithAPin = strictHintHolds(AGENT);
    stop();
    const waitedAfterTheStop = await waitForStrictHints();

    expect([firstTryWaited, laterTryWaited, waitedAfterTheStop]).toEqual([true, false, false]);
    expect([heldBeforeTheList, heldByTheList, heldWithAPin]).toEqual([false, true, false]);
  });

  it('reads the agent list again on an online notice only while a hint holds back an agent with no pin', async () => {
    vi.mocked(listAgents).mockClear().mockResolvedValue(listed(true));
    const client = new QueryClient();
    client.setQueryData(queryKeys.agents(), listed(true));
    useSecureChannelStore.setState({ pinnedElsewhere: new Set([AGENT]) });
    const stop = watchAgentListForStrictHints(client);
    // The online notice of the relay invalidates the agent list.
    const onlineNotice = (): Promise<void> => client.invalidateQueries({ queryKey: queryKeys.agents() });

    await onlineNotice();
    const readsWithAPin = vi.mocked(listAgents).mock.calls.length;
    useSecureChannelStore.setState({ pinnedElsewhere: new Set() });
    await onlineNotice();
    const readsWithNoPin = vi.mocked(listAgents).mock.calls.length;
    stop();

    expect([readsWithAPin, readsWithNoPin]).toEqual([0, 1]);
  });

  it('reads the agent list again each minute once a hint holds back an agent with no pin, and stops at a pin', async () => {
    const aMinute = 60_000;
    // TanStack runs no refetch interval on a server, and this file runs in node.
    const onTheServer = environmentManager.isServer();
    environmentManager.setIsServer(() => false);
    vi.useFakeTimers();
    vi.mocked(listAgents).mockClear().mockResolvedValue(listed(true));
    const reads = (): number => vi.mocked(listAgents).mock.calls.length;
    const client = new QueryClient();
    const stop = watchAgentListForStrictHints(client);

    const held = await strictHintHoldsBack(AGENT);
    const readsAtFirst = reads();
    await vi.advanceTimersByTimeAsync(aMinute);
    const readsAfterAMinute = reads();
    useSecureChannelStore.setState({ pinned: new Map([[AGENT, 'aaaa bbbb']]) });
    await vi.advanceTimersByTimeAsync(3 * aMinute);
    const readsAfterThePin = reads();
    stop();
    environmentManager.setIsServer(() => onTheServer);

    expect([held, readsAtFirst, readsAfterAMinute, readsAfterThePin]).toEqual([true, 1, 2, 2]);
  });
});
