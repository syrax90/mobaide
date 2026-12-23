// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { readFixture } from './__fixtures__/load';
import { buildSecureWebSocketUrl, buildWebSocketUrl } from './relayUrls';

interface UrlCase {
  name: string;
  base: string;
  path: string;
  token: string;
  expect: string;
}

const fixture = readFixture<{ url_cases: UrlCase[] }>('relay/relay_mapping.json');

describe('relay mapping golden fixtures', () => {
  it('has cases to run', () => {
    expect(fixture.url_cases.length).toBeGreaterThan(0);
  });

  it.each(fixture.url_cases)('builds $name', ({ base, path, token, expect: url }) => {
    expect(buildWebSocketUrl({ base, path, token })).toBe(url);
  });
});

describe('relay URL rules the fixtures imply but do not spell out', () => {
  it('leaves a base64url token untouched instead of percent-encoding it', () => {
    // URLSearchParams would turn `+` into `%2B` and the relay would reject the
    // JWT — hence the deliberate string concatenation in buildWebSocketUrl.
    const url = buildWebSocketUrl({
      base: 'https://relay.example.com',
      path: 'ws/user-events',
      token: 'a.b+c/d=',
    });
    expect(url).toBe('wss://relay.example.com/ws/user-events?token=a.b+c/d=');
  });

  it('trims a trailing slash off the base, matching iOS', () => {
    expect(
      buildWebSocketUrl({
        base: 'https://relay.example.com/',
        path: 'ws/user-events',
        token: 't',
      }),
    ).toBe('wss://relay.example.com/ws/user-events?token=t');
  });
});

describe('the secure channel relay route', () => {
  it('puts the purpose in the path and percent-encodes the IDs', () => {
    expect(
      buildSecureWebSocketUrl({
        base: 'https://relay.test/',
        agentId: 'agent/1',
        purpose: 'session_io',
        sessionId: 's 1&x',
        token: 'tok_-1',
      }),
    ).toBe('wss://relay.test/relay/ws/secure/agent%2F1/session_io?token=tok_-1&session_id=s%201%26x');
  });

  it('sends no session ID for a purpose that has none', () => {
    expect(
      buildSecureWebSocketUrl({
        base: 'http://localhost:8000',
        agentId: 'a1',
        purpose: 'events',
        sessionId: '',
        token: 't',
      }),
    ).toBe('ws://localhost:8000/relay/ws/secure/a1/events?token=t');
  });
});