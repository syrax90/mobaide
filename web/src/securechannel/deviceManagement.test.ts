// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AgentRequest, AgentResponse } from './requestChannel';

/**
 * PROTOCOL.md "Secure channel strict mode": the browser choice goes in the same
 * `PUT /api/secure/settings` as the mode, and the answer carries both values.
 * The request channel is a fake that answers with the settings the agent keeps.
 */
const agent = vi.hoisted((): { sent: AgentRequest[]; keeps: Record<string, unknown> } => ({
  sent: [],
  keeps: {},
}));

vi.mock('./requestTransport', () => ({
  sendAgentRequest: (_agentId: string, request: AgentRequest): Promise<AgentResponse> => {
    agent.sent.push(request);
    return Promise.resolve({ status: 200, body: agent.keeps });
  },
}));

vi.mock('./requestChannel', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./requestChannel')>()),
  isAgentAnswer: () => true,
}));

const { SECURE_SETTINGS_PATH, setStrictMode } = await import('./deviceManagement');

afterEach(() => {
  agent.sent = [];
  agent.keeps = {};
});

describe('setStrictMode', () => {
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

    const settings = await setStrictMode('agent-1', true, options);

    expect(agent.sent.map(({ method, path, body: sent }) => ({ method, path, body: sent }))).toEqual([
      { method: 'PUT', path: SECURE_SETTINGS_PATH, body },
    ]);
    expect(settings).toEqual({ strictMode: true, refuseBrowsers: keeps.refuse_browsers });
  });
});
