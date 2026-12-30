import { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getPreviews } from '../api/previewRepository';
import { queryKeys } from '../lib/queryKeys';
import type { PreviewsResponse } from '../protocol/dto/previews';
import { applyPreviewsSnapshot, readPreviews } from './previewsCache';

vi.mock('../api/previewRepository', () => ({ getPreviews: vi.fn() }));

/** A grant as the wire sends it. */
const grant = (id: string, port: number) => ({
  id,
  port,
  session_id: 's1',
  created_at: '2026-12-15T10:00:00Z',
  last_used_at: null,
  expires_at: '2026-12-16T10:00:00Z',
});

const candidate = (port: number, sessionId: string) => ({
  port,
  process_name: 'node',
  session_id: sessionId,
});

const answer = (over: Partial<PreviewsResponse> = {}): PreviewsResponse => ({
  enabled: true,
  reason: undefined,
  grants: [],
  candidates: [],
  ...over,
});

const ids = (entry: PreviewsResponse | undefined) => entry?.grants.map((row) => row.id);

const cached = (agentId: string, sessionId: string | null) =>
  client.getQueryData<PreviewsResponse>(queryKeys.previews(agentId, sessionId));

let client: QueryClient;

beforeEach(() => {
  client = new QueryClient();
});

afterEach(() => {
  client.clear();
});

describe('applyPreviewsSnapshot', () => {
  beforeEach(() => {
    client.setQueryData(queryKeys.previews('a1', 's1'), answer({ candidates: [candidate(5173, 's1')] }));
    client.setQueryData(queryKeys.previews('a1', 's2'), answer({ candidates: [candidate(3000, 's2')] }));
    client.setQueryData(queryKeys.previews('a1', null), answer());
    client.setQueryData(queryKeys.previews('a2', 's1'), {
      ...answer({ candidates: [candidate(8080, 's1')] }),
      grants: [grant('other', 8080)],
    });
  });

  it("writes the agent's grants into every session's entry and keeps each session's ports", () => {
    const grants = [grant('g1', 5173), grant('g2', 3000)];

    expect(applyPreviewsSnapshot(client, 'a1', { enabled: true, reason: null, grants })).toBe('applied');

    for (const [sessionId, ports] of [
      ['s1', [candidate(5173, 's1')]],
      ['s2', [candidate(3000, 's2')]],
      [null, []],
    ] as const) {
      expect(cached('a1', sessionId)).toMatchObject({ enabled: true, candidates: ports });
      expect(ids(cached('a1', sessionId))).toEqual(['g1', 'g2']);
    }
    expect(ids(cached('a2', 's1'))).toEqual(['other']);
    expect(cached('a2', 's1')?.candidates).toEqual([candidate(8080, 's1')]);
  });

  it('clears the ports of every entry when previews turn off', () => {
    applyPreviewsSnapshot(client, 'a1', { enabled: false, reason: 'previews_off', grants: [] });

    for (const sessionId of ['s1', 's2', null]) {
      expect(cached('a1', sessionId)).toEqual(
        answer({ enabled: false, reason: 'previews_off', grants: [], candidates: [] }),
      );
    }
    expect(cached('a2', 's1')?.candidates).toEqual([candidate(8080, 's1')]);
  });

  it('drops a payload it cannot read and leaves the cache alone', () => {
    const before = cached('a1', 's1');

    for (const payload of [
      null,
      { enabled: 'yes', reason: null, grants: [] },
      { enabled: true, reason: null },
      { enabled: true, reason: null, grants: [{ id: 'g1' }] },
    ]) {
      expect(applyPreviewsSnapshot(client, 'a1', payload)).toBe('dropped');
    }
    expect(cached('a1', 's1')).toBe(before);
  });

  it('wins over a GET that was in flight when it arrived', async () => {
    // The poll's answer was read before the grant opened: it must not bring the old list back.
    const key = queryKeys.previews('a1', 's1');
    let respond: (value: PreviewsResponse) => void = () => undefined;
    vi.mocked(getPreviews).mockReturnValueOnce(
      new Promise<PreviewsResponse>((resolve) => {
        respond = resolve;
      }),
    );
    const polling = client.fetchQuery({
      queryKey: key,
      queryFn: () => readPreviews(client, 'a1', 's1'),
    });

    applyPreviewsSnapshot(client, 'a1', { enabled: true, reason: null, grants: [grant('g1', 5173)] });
    respond(answer({ grants: [], candidates: [candidate(5173, 's1')] }));
    await polling;

    expect(ids(cached('a1', 's1'))).toEqual(['g1']);
    expect(cached('a1', 's1')?.candidates).toEqual([candidate(5173, 's1')]);
  });
});
