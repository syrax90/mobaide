// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SecureChannelKeyStore } from '../securechannel/keyStore';
import { generateKeyPair } from '../securechannel/noiseIk';
import {
  accountDeviceKey,
  installSecureChannelRuntime,
  pinEnrolledAgent,
} from '../securechannel/runtime';
import { fakeEventTarget } from './__testing__/fakeEventTarget';
import { fakeScheduler, recordingSocketFactory, settle } from './__testing__/fakeSocket';
import { disposeAllChannels } from './liveChannels';
import type { WebSocketChannel } from './webSocketChannel';

/**
 * The channels of an agent on a real key store: with no pinned key they open no
 * socket at all, and the pin of an approval or a pairing starts them.
 */
const tokens = vi.hoisted(() => ({ minted: 0 }));

vi.mock('../auth/agentTokens', () => ({
  ensureAgentToken: () => {
    tokens.minted += 1;
    return Promise.resolve('agent-jwt');
  },
  clearAgentToken: () => undefined,
}));

const { AutoScanChannel, ChatSessionChannel, SessionIoChannel, createAgentEventsChannel } =
  await import('./channels');

const USER = 'user-1';
const AGENT = 'agent-1';

let store: SecureChannelKeyStore;

beforeEach(() => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  vi.stubGlobal('window', { ...fakeEventTarget(), location: { origin: 'https://app.test' } });
  tokens.minted = 0;
  store = new SecureChannelKeyStore(new IDBFactory());
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => USER,
    x25519Supported: () => Promise.resolve(true),
  });
});

afterEach(() => {
  disposeAllChannels();
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
});

type Overrides = NonNullable<Parameters<typeof createAgentEventsChannel>[1]>;

const CHANNELS: [string, (overrides: Overrides) => WebSocketChannel, string][] = [
  ['events', (overrides) => createAgentEventsChannel(AGENT, overrides), 'events?token=agent-jwt'],
  [
    'terminal',
    (overrides) => new SessionIoChannel(AGENT, 's1', overrides).channel,
    'session_io?token=agent-jwt&session_id=s1',
  ],
  [
    'chat',
    (overrides) => new ChatSessionChannel(AGENT, 's1', () => undefined, overrides).channel,
    'session_io?token=agent-jwt&session_id=s1',
  ],
  [
    'Auto Scan',
    (overrides) => new AutoScanChannel(AGENT, { subscribe: ['proj-a'], ...overrides }).channel,
    'autoscan?token=agent-jwt',
  ],
];

describe('an agent that this device has no pin for', () => {
  it.each(CHANNELS)(
    'gets no %s socket, stops trying, and gets one secure socket once the pin arrives',
    async (_name, open, route) => {
      const { sockets, socketFactory } = recordingSocketFactory();
      const timers = fakeScheduler();
      const channel = open({ scheduler: timers.scheduler, socketFactory });

      channel.connect();
      await vi.waitFor(async () => {
        await settle();
        if (timers.pending.length > 0) timers.runNext();
        expect(channel.currentState.status).toBe('stopped');
      });

      expect(sockets).toEqual([]);
      expect(tokens.minted).toBe(0);
      expect(timers.pending).toEqual([]);

      const keys = await accountDeviceKey();
      if (keys.kind !== 'ready') throw new Error(`the device key is ${keys.kind}`);
      const agentKey = (await generateKeyPair()).publicKey;
      expect(await pinEnrolledAgent(USER, AGENT, agentKey, keys.deviceKey, false)).toBe('pinned');
      await vi.waitFor(() => {
        expect(sockets).toHaveLength(1);
      });

      expect(sockets[0]?.url).toBe(`wss://app.test/relay/ws/secure/${AGENT}/${route}`);
      channel.disconnect();
    },
  );
});