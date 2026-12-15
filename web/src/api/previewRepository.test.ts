import { afterEach, describe, expect, it, vi } from 'vitest';

// Hand-written stand-in for the typed agent client, as in
// `voiceRepository.test.ts`: what is under test is the repository's own
// request shape and error mapping.
const agent = vi.hoisted(() => ({
  results: [] as { data?: unknown; error?: unknown; response: Response }[],
  requests: [] as { agentId: string; method: string; path: string; init: unknown }[],
}));

vi.mock('./clients', () => ({
  createAgentClient: (agentId: string) => {
    const call = (method: string) => (path: string, init: unknown) => {
      agent.requests.push({ agentId, method, path, init });
      const next = agent.results.shift();
      if (next === undefined) return Promise.reject(new Error(`unexpected ${method} ${path}`));
      return Promise.resolve(next);
    };
    return { GET: call('GET'), POST: call('POST'), PUT: call('PUT'), DELETE: call('DELETE') };
  },
}));

vi.mock('./auth', () => ({
  prepareAgentToken: () => Promise.resolve(),
  getAgentToken: (agentId: string) => `mobile-token-of-${agentId}`,
}));

const { createPreview, launchPreview, previewErrorCode } = await import('./previewRepository');
const { toApiError } = await import('./errors');

/** The relay's answers to the launch route, and what it was sent. */
const relay = {
  answers: [] as Response[],
  requests: [] as { url: string; init: RequestInit }[],
};

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

const stubRelay = () => {
  vi.stubGlobal('fetch', (url: string, init: RequestInit) => {
    relay.requests.push({ url, init });
    const next = relay.answers.shift();
    return next === undefined ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve(next);
  });
};

afterEach(() => {
  agent.results.length = 0;
  agent.requests.length = 0;
  relay.answers.length = 0;
  relay.requests.length = 0;
  vi.unstubAllGlobals();
});

describe('createPreview', () => {
  it('posts the port and the session to the agent and reads the grant', async () => {
    agent.results.push({
      data: {
        id: 'g1',
        port: 5173,
        session_id: 's1',
        created_at: '2026-12-15T10:00:00Z',
        last_used_at: null,
        expires_at: '2026-12-16T10:00:00Z',
      },
      response: new Response(null, { status: 201 }),
    });

    const grant = await createPreview('a1', 5173, 's1');

    expect(grant).toMatchObject({ id: 'g1', port: 5173 });
    expect(agent.requests).toEqual([
      { agentId: 'a1', method: 'POST', path: '/api/previews', init: { body: { port: 5173, session_id: 's1' } } },
    ]);
  });
});

describe('launchPreview', () => {
  it.each([
    ['a path', '/path?x=1'],
    ['no path', null],
  ])("asks the relay's own route with the agent's mobile token for %s", async (_label, path) => {
    stubRelay();
    relay.answers.push(json(200, { url: 'https://p-abc.preview.example/launch?t=1', expires_in: 60 }));

    const launch = await launchPreview('a1', 'g1', path);

    expect(launch).toEqual({ url: 'https://p-abc.preview.example/launch?t=1', expires_in: 60 });
    // Not under `/proxy`: the relay answers this itself.
    expect(relay.requests.map((request) => request.url)).toEqual(['/api/preview/agents/a1/grants/g1/launch']);
    const init = relay.requests[0]?.init ?? {};
    expect(init.method).toBe('POST');
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer mobile-token-of-a1');
    expect(init.credentials).toBe('omit');
    expect(JSON.parse(init.body as string)).toEqual({ path });
  });

  it('raises the coded refusal of the relay', async () => {
    stubRelay();
    relay.answers.push(
      json(404, { detail: { code: 'grant_not_found', message: 'That preview closed.' } }),
    );

    const launching = launchPreview('a1', 'g1', null);

    await expect(launching).rejects.toMatchObject({ status: 404, message: 'That preview closed.' });
    expect(previewErrorCode(await launching.catch((error: unknown) => error))).toBe('grant_not_found');
  });
});

describe('previewErrorCode', () => {
  it('reads the code of each refusal shape, and none from anything else', () => {
    const refusal = (body: unknown) => toApiError(new Response(null, { status: 409 }), body);

    expect(previewErrorCode(refusal({ detail: { code: 'no_listener', message: 'Nothing listens.' } }))).toBe(
      'no_listener',
    );
    // The strict-mode answer of the secure channel layer carries only a string.
    expect(previewErrorCode(refusal({ detail: 'secure_channel_required' }))).toBe('secure_channel_required');
    expect(previewErrorCode(refusal({ detail: 'Not allowed.' }))).toBeNull();
    expect(previewErrorCode(refusal({ detail: { message: 'No code.' } }))).toBeNull();
    expect(previewErrorCode(new TypeError('Failed to fetch'))).toBeNull();
  });
});
