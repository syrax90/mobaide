// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AgentRequest, AgentResponse } from './requestChannel';

/**
 * PROTOCOL.md "Secure channel strict mode": the browser choice goes in the same
 * `PUT /api/secure/settings` as the mode, and the answer carries both values.
 * The request channel is a fake that answers with the settings the agent keeps.
 */
const agent = vi.hoisted(
  (): { sent: AgentRequest[]; targets: string[]; keeps: Record<string, unknown>; pins: string[] } => ({
    sent: [],
    /** The agent of each request. */
    targets: [],
    keeps: {},
    /** The agents that this device has a pinned key for. */
    pins: [],
  }),
);

vi.mock('./requestTransport', () => ({
  sendAgentRequest: (agentId: string, request: AgentRequest): Promise<AgentResponse> => {
    agent.targets.push(agentId);
    agent.sent.push(request);
    return Promise.resolve({ status: 200, body: agent.keeps });
  },
}));

vi.mock('./requestChannel', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./requestChannel')>()),
  isAgentAnswer: () => true,
}));

vi.mock('./runtime', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./runtime')>()),
  accountDeviceKey: () =>
    Promise.resolve({
      kind: 'ready',
      userId: 'user-1',
      store: {
        pinnedAgentKeys: () =>
          Promise.resolve(new Map(agent.pins.map((agentId) => [agentId, new Uint8Array(32)]))),
      },
    }),
}));

const { SECURE_SETTINGS_PATH, orderAccountDeviceRemoval, removedEverywhere, turnOnStrictMode } =
  await import('./deviceManagement');

afterEach(() => {
  agent.sent = [];
  agent.targets = [];
  agent.keeps = {};
  agent.pins = [];
});

describe('turnOnStrictMode', () => {
  it.each([
    [
      'with the browser choice',
      { refuseBrowsers: true },
      { strict_mode: true, refuse_browsers: true },
      { strict_mode: true, refuse_browsers: true },
    ],
    ['without it', {}, { strict_mode: true }, { strict_mode: true, refuse_browsers: false }],
  ])('sends one order %s and answers what the agent keeps', async (_case, options, body, keeps) => {
    agent.keeps = keeps;

    const settings = await turnOnStrictMode('agent-1', options);

    expect(agent.sent.map(({ method, path, body: sent }) => ({ method, path, body: sent }))).toEqual([
      { method: 'PUT', path: SECURE_SETTINGS_PATH, body },
    ]);
    expect(settings).toEqual({ strictMode: true, refuseBrowsers: keeps.refuse_browsers });
  });
});

/**
 * The account removal report: a computer that can use the secure channel and
 * has no pinned key on this device still lists the removed device, so it shows
 * as not removed and gets no order.
 */
describe('orderAccountDeviceRemoval', () => {
  const REMOVED_DEVICE = '11111111-1111-4111-8111-111111111111';
  const OWN_DEVICE = '22222222-2222-4222-8222-222222222222';
  const computers = [
    { agentId: 'pinned', online: true, canSecure: true },
    { agentId: 'no-pin', online: true, canSecure: true },
    { agentId: 'old', online: true, canSecure: false },
  ];
  const kinds = (results: Awaited<ReturnType<typeof orderAccountDeviceRemoval>>) =>
    results.map(({ computer, outcome }) => [computer.agentId, outcome.kind]);

  it('reports a computer without a pinned key as not removed, and sends it no order', async () => {
    agent.pins = ['pinned'];

    const results = await orderAccountDeviceRemoval(REMOVED_DEVICE, OWN_DEVICE, computers, 1);

    expect(kinds(results)).toEqual([
      ['pinned', 'sent'],
      ['no-pin', 'notPinned'],
    ]);
    expect(agent.targets).toEqual(['pinned']);
    expect(removedEverywhere(results)).toBe(false);
  });

  it('still reports that computer when this device has no pinned key at all', async () => {
    const results = await orderAccountDeviceRemoval(REMOVED_DEVICE, OWN_DEVICE, computers, 1);

    expect(kinds(results)).toEqual([
      ['pinned', 'notPinned'],
      ['no-pin', 'notPinned'],
    ]);
    expect(agent.targets).toEqual([]);
    expect(removedEverywhere(results)).toBe(false);
  });
});
