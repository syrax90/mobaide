import { afterEach, describe, expect, it, vi } from 'vitest';

// Hand-written stand-in for the typed agent client, as in
// `gitRepository.test.ts`. The module has no relay client here, so a call to
// the account list would fail.
const agent = vi.hoisted(() => ({
  results: [] as { data?: unknown; error?: unknown; response: Response }[],
  requests: [] as { agentId: string; method: string; path: string; init: unknown }[],
}));

vi.mock('./clients', () => ({
  createAgentClient: (agentId: string) => {
    const call = (method: string) => (path: string, init?: unknown) => {
      agent.requests.push({ agentId, method, path, init });
      const next = agent.results.shift();
      if (next === undefined) return Promise.reject(new Error(`unexpected ${method} ${path}`));
      return Promise.resolve(next);
    };
    return { GET: call('GET'), POST: call('POST'), DELETE: call('DELETE') };
  },
}));

const { createAgentCustomAgentType, deleteAgentCustomAgentType, listAgentCustomAgentTypes } =
  await import('./customAgentTypeRepository');

const ROW = {
  id: 'ab12cd34ef56',
  name: 'Aider',
  command: 'aider --model opus',
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:00Z',
};
const TYPE = {
  id: 'ab12cd34ef56',
  name: 'Aider',
  command: 'aider --model opus',
  createdAt: '2026-12-01T10:00:00Z',
  updatedAt: '2026-12-01T10:00:00Z',
};

const answer = (status: number, body: { data?: unknown; error?: unknown }): void => {
  agent.results.push({ ...body, response: new Response(null, { status }) });
};

afterEach(() => {
  agent.results.length = 0;
  agent.requests.length = 0;
});

describe('the custom agent types of a computer', () => {
  it('reads, adds and deletes them on that computer only', async () => {
    answer(200, { data: { types: [ROW] } });
    answer(201, { data: ROW });
    answer(204, {});

    expect(await listAgentCustomAgentTypes('a1')).toEqual({ types: [TYPE] });
    expect(
      await createAgentCustomAgentType('a1', { name: 'Aider', command: 'aider --model opus' }),
    ).toEqual(TYPE);
    await deleteAgentCustomAgentType('a1', TYPE.id);

    expect(agent.requests).toEqual([
      { agentId: 'a1', method: 'GET', path: '/api/custom-agent-types', init: undefined },
      {
        agentId: 'a1',
        method: 'POST',
        path: '/api/custom-agent-types',
        init: { body: { name: 'Aider', command: 'aider --model opus' } },
      },
      {
        agentId: 'a1',
        method: 'DELETE',
        path: '/api/custom-agent-types/{type_id}',
        init: { params: { path: { type_id: TYPE.id } } },
      },
    ]);
  });

  it('takes a delete of a type that is gone as done, and no other refusal', async () => {
    answer(404, { error: { detail: 'Custom agent type not found' } });
    await expect(deleteAgentCustomAgentType('a1', TYPE.id)).resolves.toBeUndefined();

    answer(403, { error: { detail: 'forbidden' } });
    await expect(deleteAgentCustomAgentType('a1', TYPE.id)).rejects.toMatchObject({ status: 403 });
  });
});
