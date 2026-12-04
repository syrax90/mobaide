import { describe, expect, it } from 'vitest';
import { agentApiPath, isValidAgentId, isValidSessionId, isValidUserId } from './ids';

/**
 * An ID that fails its rule opens nothing and pins nothing, and a request that
 * is not exactly an agent API call is refused. Neither may ever be read as
 * "not an agent call", because that reading selects the plaintext route.
 */
describe('agentApiPath', () => {
  it('gives the decoded API path of a call to this agent', () => {
    expect(agentApiPath('/proxy/A1/api/sessions', 'A1')).toBe('/api/sessions');
    expect(
      agentApiPath('https://app.test/proxy/A1/api/sessions/a%20b/git/status?etag=1', 'A1'),
    ).toBe('/api/sessions/a b/git/status');
  });

  it.each([
    ['the proxy route of another agent', '/proxy/A2/api/sessions'],
    ['the agent ID in an escaped form', '/proxy/%41%31/api/sessions'],
    ['a route that is not the agent API', '/proxy/A1/other/sessions'],
    ['a relay route', '/api/agents'],
    ['a proxy route under a prefix', '/prefix/proxy/A1/api/sessions'],
    ['an empty path part', '/proxy/A1/api//sessions'],
    ['a session ID with an encoded slash', '/proxy/A1/api/sessions/a%2Fb'],
    ['a session ID that climbs out of the route', '/proxy/A1/api/sessions/..%2F..%2Fagents'],
    ['a session ID with an encoded question mark', '/proxy/A1/api/sessions/a%3Fb'],
    ['a session ID with an encoded hash', '/proxy/A1/api/sessions/a%23b'],
    ['a path part with a control character', '/proxy/A1/api/projects/a%00b'],
    ['a path part with a backslash', '/proxy/A1/api/projects/a%5Cb'],
    ['an escape that does not decode', '/proxy/A1/api/projects/%E0%A4%A'],
  ])('refuses %s', (_name, url) => {
    expect(agentApiPath(url, 'A1')).toBeNull();
  });

  it('refuses every request for an agent ID that is not valid', () => {
    expect(agentApiPath('/proxy/a%2Fb/api/sessions', 'a/b')).toBeNull();
    expect(agentApiPath('/proxy//api/sessions', '')).toBeNull();
  });
});

describe('ID rules', () => {
  it('takes an agent ID of 1 to 64 characters of the wire alphabet only', () => {
    for (const valid of ['A1', 'a_b-c', 'a'.repeat(64)]) {
      expect(isValidAgentId(valid), valid).toBe(true);
    }
    for (const invalid of ['', 'a'.repeat(65), 'a/b', 'a.b', 'a b', 'a%2Fb', 'ä', 'A1\n', null, 7]) {
      expect(isValidAgentId(invalid), JSON.stringify(invalid)).toBe(false);
    }
  });

  it('refuses a session ID that could change the shape of a path', () => {
    for (const valid of ['s-1', 's 1&x', 'сессия', 'x'.repeat(255)]) {
      expect(isValidSessionId(valid), valid).toBe(true);
    }
    for (const invalid of [
      '',
      '.',
      '..',
      'a/b',
      'a?b',
      'a#b',
      'a\nb',
      'x'.repeat(256),
      'é'.repeat(128),
      undefined,
    ]) {
      expect(isValidSessionId(invalid), JSON.stringify(invalid)).toBe(false);
    }
  });

  it('takes a user ID outside the agent ID alphabet as no account', () => {
    for (const valid of ['user-1', '0f3a9c1b2d4e', 'U_1', 'u'.repeat(64)]) {
      expect(isValidUserId(valid), valid).toBe(true);
    }
    for (const invalid of [
      '',
      '   ',
      'user\u0000',
      'u'.repeat(65),
      'user@example.com',
      'a/b',
      'a.b',
      'ä',
      null,
      undefined,
      7,
    ]) {
      expect(isValidUserId(invalid), JSON.stringify(invalid)).toBe(false);
    }
  });
});
