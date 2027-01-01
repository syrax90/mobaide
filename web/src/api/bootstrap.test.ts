import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  APP_PROTOCOL_VERSION,
  checkVersionGate,
  fetchServerInfo,
  type ServerInfo,
} from './bootstrap';

function serverInfo(overrides: Partial<ServerInfo> = {}): ServerInfo {
  return {
    serverVersion: '1.2.3',
    protocolVersions: [8, 9],
    minClientVersion: 8,
    googleClientId: null,
    appleWebClientId: null,
    richAnswers: false,
    preview: false,
    ...overrides,
  };
}

function stubVersionProbe(body: Record<string, unknown>): void {
  vi.stubGlobal('fetch', () =>
    Promise.resolve(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  );
}

const VERSION_BODY = {
  server_version: '1.2.3',
  protocol_versions: [7],
  min_client_version: 7,
};

describe('fetchServerInfo', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('reads each provider id out of the one anonymous probe', async () => {
    stubVersionProbe({
      ...VERSION_BODY,
      google_client_id: 'web-client.apps.googleusercontent.com',
      apple_web_client_id: 'com.mobaide.app.web',
    });

    const info = await fetchServerInfo();

    // The SPA is static files with no build-time config channel, so this call
    // is the only place either id can come from.
    expect(info.googleClientId).toBe('web-client.apps.googleusercontent.com');
    expect(info.appleWebClientId).toBe('com.mobaide.app.web');
  });

  it('reports an unconfigured provider as null, never undefined', async () => {
    // A server older than this feature omits the key outright.
    stubVersionProbe(VERSION_BODY);

    const info = await fetchServerInfo();

    // `AppleSignInButton` hides itself on `=== null`; leaving it undefined
    // would mount a button that initialises the SDK with no client id.
    expect(info.appleWebClientId).toBeNull();
    expect(info.googleClientId).toBeNull();
  });

  const PREVIEW: [string, unknown, boolean][] = [
    ['an explicit true', { preview: true }, true],
    ['the string "true"', { preview: 'true' }, false],
    ['no preview key', { other: true }, false],
    ['null capabilities', null, false],
    ['capabilities that are not a map', 'preview', false],
    ['capabilities as a list', ['preview'], false],
  ];

  it.each(PREVIEW)('reads %s as preview %s without failing the probe', async (_label, capabilities, expected) => {
    // The session menus show Preview… only for a relay that serves the launch route.
    stubVersionProbe({ ...VERSION_BODY, capabilities });

    const info = await fetchServerInfo();

    expect(info.preview).toBe(expected);
    expect(info.minClientVersion).toBe(7);
  });

  it('reads a relay that sends no capabilities as without previews', async () => {
    stubVersionProbe(VERSION_BODY);

    expect((await fetchServerInfo()).preview).toBe(false);
  });
});

describe('fetchServerInfo — rich answers', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each<[string, unknown, boolean]>([
    ['an explicit true', { rich_answers: true }, true],
    ['a server older than the switch', undefined, false],
    ['the switch off', { rich_answers: false }, false],
    ['a value that is not a boolean', { rich_answers: 'true' }, false],
    ['capabilities this client cannot read', 'all', false],
  ])('reads the switch from %s and still passes the probe', async (_name, capabilities, on) => {
    stubVersionProbe(capabilities === undefined ? VERSION_BODY : { ...VERSION_BODY, capabilities });

    const info = await fetchServerInfo();

    expect(info.richAnswers).toBe(on);
    expect(info.protocolVersions).toEqual([7]);
  });
});

describe('checkVersionGate', () => {
  it('passes when the client version is offered and at or above the minimum', () => {
    expect(
      checkVersionGate(serverInfo({ protocolVersions: [8, 9, 10], minClientVersion: 8 })),
    ).toBeNull();
  });

  it('speaks protocol version 9, the same number as the Android and iOS apps', () => {
    expect(checkVersionGate(serverInfo({ protocolVersions: [9], minClientVersion: 9 }))).toBeNull();
    expect(
      checkVersionGate(serverInfo({ protocolVersions: [8], minClientVersion: 8 })),
    ).not.toBeNull();
  });

  it('passes when the client is exactly the minimum and the only protocol', () => {
    expect(
      checkVersionGate(
        serverInfo({
          protocolVersions: [APP_PROTOCOL_VERSION],
          minClientVersion: APP_PROTOCOL_VERSION,
        }),
      ),
    ).toBeNull();
  });

  it('fails when the server has moved past this client', () => {
    const gate = checkVersionGate(
      serverInfo({ protocolVersions: [10, 11], minClientVersion: 10 }),
    );

    expect(gate).not.toBeNull();
    expect(gate?.minClientVersion).toBe(10);
    expect(gate?.reason).toContain(`v${String(APP_PROTOCOL_VERSION)}`);
  });

  it('fails when the version is dropped from the set despite a lower minimum', () => {
    // Set membership, not a range: min 6 admits this client, but the server
    // no longer speaks v9, so the handshake would still fail.
    expect(
      checkVersionGate(serverInfo({ protocolVersions: [6, 7, 8], minClientVersion: 6 })),
    ).not.toBeNull();
  });

  it('fails when the server advertises no protocols at all', () => {
    expect(
      checkVersionGate(serverInfo({ protocolVersions: [], minClientVersion: 0 })),
    ).not.toBeNull();
  });
});
