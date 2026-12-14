import { afterEach, describe, expect, it, vi } from 'vitest';

// Hand-written stand-in for the typed client, as in `templateRepository.test.ts`:
// `relayClient` is built with the SPA's relative base URL, which the undici
// Request under vitest refuses to parse. What the repository hands the client
// is what is under test.
const relay = vi.hoisted(() => ({
  results: [] as { data?: unknown; error?: unknown; response: Response }[],
  calls: [] as { method: string; path: string; options: unknown }[],
}));

function respond(method: string) {
  return (path: string, options?: unknown) => {
    relay.calls.push({ method, path, options });
    const next = relay.results.shift();
    if (next === undefined) return Promise.reject(new Error(`unexpected ${method} ${path}`));
    return Promise.resolve(next);
  };
}

vi.mock('./clients', () => ({
  relayClient: { GET: respond('GET'), PUT: respond('PUT'), DELETE: respond('DELETE') },
}));

const { deleteAgent, listAgents, reorderAgents } = await import('./agentRepository');

afterEach(() => {
  relay.results.length = 0;
  relay.calls.length = 0;
});

const noContent = (): Response => new Response(null, { status: 204 });

describe('deleteAgent', () => {
  it('sends no query for a plain remove', async () => {
    relay.results.push({ response: noContent() });

    await deleteAgent('agent-1');

    expect(relay.calls).toEqual([
      {
        method: 'DELETE',
        path: '/api/agents/{agent_id}',
        options: { params: { path: { agent_id: 'agent-1' } } },
      },
    ]);
  });

  it('asks the relay to uninstall when requested', async () => {
    relay.results.push({ response: noContent() });

    await deleteAgent('agent-1', true);

    expect(relay.calls[0]?.options).toEqual({
      params: { path: { agent_id: 'agent-1' }, query: { uninstall: true } },
    });
  });
});

describe('listAgents supportsUninstall', () => {
  const summary = (agentId: string, extra: Record<string, unknown>) => ({
    agent_id: agentId,
    name: agentId,
    online: true,
    created_at: '2026-08-04T10:00:00Z',
    last_seen_at: null,
    ...extra,
  });

  it('maps the flag and defaults it to false when the relay omits it', async () => {
    relay.results.push({
      data: [
        summary('capable', { supports_uninstall: true }),
        summary('older', {}),
      ],
      response: new Response(null, { status: 200 }),
    });

    const agents = await listAgents();

    expect(
      Object.fromEntries(agents.map((agent) => [agent.agentId, agent.supportsUninstall])),
    ).toEqual({ capable: true, older: false });
  });
});

describe('agent order', () => {
  const summary = (agentId: string, online: boolean) => ({
    agent_id: agentId,
    name: `name-${agentId}`,
    online,
    created_at: '2026-08-04T10:00:00Z',
    last_seen_at: null,
  });
  const ok = (): Response => new Response(null, { status: 200 });

  it("lists online agents first and keeps the account's order inside each part", async () => {
    // The relay answers in the user's order; names would sort differently.
    relay.results.push({
      data: [
        summary('zed', false),
        summary('mid', true),
        summary('abe', false),
        summary('top', true),
      ],
      response: ok(),
    });

    const agents = await listAgents();

    expect(agents.map((agent) => agent.agentId)).toEqual(['mid', 'top', 'zed', 'abe']);
  });

  it('saves the whole order and answers with the list the relay sends back', async () => {
    relay.results.push({
      data: [summary('b', false), summary('a', true), summary('c', true)],
      response: ok(),
    });

    const agents = await reorderAgents(['b', 'a', 'c']);

    expect(relay.calls).toEqual([
      { method: 'PUT', path: '/api/agents/order', options: { body: { agent_ids: ['b', 'a', 'c'] } } },
    ]);
    expect(agents.map((agent) => agent.agentId)).toEqual(['a', 'c', 'b']);
  });

  it('throws when the relay refuses the order', async () => {
    relay.results.push({
      error: { detail: 'agent_ids must not contain duplicates' },
      response: new Response(null, { status: 422 }),
    });

    await expect(reorderAgents(['a', 'a'])).rejects.toThrow();
  });
});
