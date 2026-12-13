// @vitest-environment node
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { settle } from '../realtime/__testing__/fakeSocket';
import type { LinkedAgent, LinkedAgents } from './deviceLink';
import type { PendingLink } from './linkDevice';

/**
 * The last steps of the new device (PROTOCOL.md "Secure channel device
 * approval", steps 4 and 5), on a real key store: which agent keys are pinned
 * and which approval tickets are kept. The relay routes are not used.
 */
vi.mock('../api/deviceLinkRepository', () => ({
  startDeviceLink: () => Promise.reject(new Error('not used')),
  readDeviceLink: () => Promise.reject(new Error('not used')),
  deleteDeviceLink: () => Promise.resolve(),
}));

const { bytesToHex } = await import('./keyFingerprint');
const { SecureChannelKeyStore } = await import('./keyStore');
const { pinLinkedAgents } = await import('./linkDevice');
const { generateKeyPair } = await import('./noiseIk');
const { activateAccount, installSecureChannelRuntime, resolveAgentSecurity, useSecureChannelStore } =
  await import('./runtime');

type X25519KeyPair = import('./noiseIk').X25519KeyPair;
type Bytes = import('./noiseIk').Bytes;

const USER = 'user-1';
const APPROVER = 'Pixel 8';

let store: InstanceType<typeof SecureChannelKeyStore>;
let deviceKey: X25519KeyPair;

beforeEach(async () => {
  vi.stubGlobal('IDBKeyRange', IDBKeyRange);
  store = new SecureChannelKeyStore(new IDBFactory());
  installSecureChannelRuntime({
    keyStore: store,
    userId: () => USER,
    x25519Supported: () => Promise.resolve(true),
  });
  // Sign-in makes the device key. The approval only reads it.
  activateAccount(USER);
  await resolveAgentSecurity('agent-1');
  const made = await store.deviceKey(USER);
  if (made === null) throw new Error('the device key is not stored');
  deviceKey = made;
});

afterEach(() => {
  installSecureChannelRuntime(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const newKey = async (): Promise<Bytes> => (await generateKeyPair()).publicKey;

/** The link of the code that this device showed. */
const link = (): PendingLink => ({
  linkId: 'ab'.repeat(16),
  expiresAt: 0,
  code: 'not used',
  userId: USER,
  deviceKey: deviceKey.publicKey,
  linkSecret: new Uint8Array(32),
});

const approvedWith = (agents: LinkedAgent[]): LinkedAgents => ({
  approvedBy: { name: APPROVER, platform: 'android' },
  agents,
});

const withTicket = (agentId: string, key: Bytes, ticket: string): LinkedAgent => ({
  agentId,
  agentKey: bytesToHex(key),
  order: 'ticket',
  ticket,
});

describe('pinLinkedAgents', () => {
  it('keeps the ticket of each agent whose key is pinned now, and none for a different key that the user did not accept', async () => {
    const [fresh, same, keptOld, offeredForKept, replacedOld, offeredForReplaced, older] =
      await Promise.all(Array.from({ length: 7 }, newKey));
    if (!fresh || !same || !keptOld || !offeredForKept || !replacedOld || !offeredForReplaced || !older) {
      throw new Error('a key was not made');
    }
    await store.pinAgentKey(USER, 'agent-same', same);
    await store.pinAgentKey(USER, 'agent-kept', keptOld);
    await store.pinAgentKey(USER, 'agent-replaced', replacedOld);
    // A ticket from an older approval, for the key that the user replaces now.
    await store.holdApprovalTicket(USER, 'agent-replaced', replacedOld, deviceKey.publicKey, {
      ticket: 'b2xkLXRpY2tldA',
      approverName: 'Old phone',
      storedAt: Date.now(),
    });
    const asked: string[] = [];

    const result = await pinLinkedAgents(
      link(),
      approvedWith([
        withTicket('agent-new', fresh, 'dGlja2V0LW5ldw'),
        withTicket('agent-same', same, 'dGlja2V0LXNhbWU'),
        withTicket('agent-kept', offeredForKept, 'dGlja2V0LWtlcHQ'),
        withTicket('agent-replaced', offeredForReplaced, 'dGlja2V0LXJlcGxhY2Vk'),
        // An agent that reads no tickets: the approving phone sent an add order.
        { agentId: 'agent-older', agentKey: bytesToHex(older), order: 'sent' },
      ]),
      (agentId) => {
        asked.push(agentId);
        return Promise.resolve(agentId === 'agent-replaced');
      },
    );

    expect(result).toEqual({
      kind: 'done',
      approverName: APPROVER,
      outcomes: [
        { agentId: 'agent-new', status: 'pinned', order: 'ticket' },
        { agentId: 'agent-same', status: 'same', order: 'ticket' },
        { agentId: 'agent-kept', status: 'kept', order: 'ticket' },
        { agentId: 'agent-replaced', status: 'pinned', order: 'ticket' },
        { agentId: 'agent-older', status: 'pinned', order: 'sent' },
      ],
    });
    expect(asked).toEqual(['agent-kept', 'agent-replaced']);
    const tickets = await store.approvalTickets(USER);
    expect(
      [...tickets].map(([agentId, held]) => [agentId, held.ticket, held.approverName]).sort(),
    ).toEqual([
      ['agent-new', 'dGlja2V0LW5ldw', APPROVER],
      ['agent-replaced', 'dGlja2V0LXJlcGxhY2Vk', APPROVER],
      ['agent-same', 'dGlja2V0LXNhbWU', APPROVER],
    ]);
    expect(await store.pinnedAgentKey(USER, 'agent-kept')).toEqual(keptOld);
    expect(await store.pinnedAgentKey(USER, 'agent-replaced')).toEqual(offeredForReplaced);
    expect([...useSecureChannelStore.getState().approvalTickets.keys()].sort()).toEqual([
      'agent-new',
      'agent-replaced',
      'agent-same',
    ]);
  });

  it('opens no connection to an agent between its pin and its stored ticket', async () => {
    const key = await newKey();
    const ticket = 'dGlja2V0LW9uZQ';
    const storeTicket = store.holdApprovalTicket.bind(store);
    const other: {
      security: ReturnType<typeof resolveAgentSecurity> | null;
      resolvedBeforeTheTicket: boolean | null;
    } = { security: null, resolvedBeforeTheTicket: null };
    // Another connection to the agent starts when the key is pinned and the
    // ticket is not stored yet.
    vi.spyOn(store, 'holdApprovalTicket').mockImplementation(async (...stored) => {
      let resolved = false;
      other.security = resolveAgentSecurity('agent-1');
      void other.security.then(() => {
        resolved = true;
      });
      for (let turn = 0; turn < 10; turn += 1) await settle();
      other.resolvedBeforeTheTicket = resolved;
      await storeTicket(...stored);
    });

    const result = await pinLinkedAgents(
      link(),
      approvedWith([withTicket('agent-1', key, ticket)]),
      () => Promise.resolve(false),
    );

    expect(result).toMatchObject({ outcomes: [{ agentId: 'agent-1', status: 'pinned' }] });
    expect(other.resolvedBeforeTheTicket).toBe(false);
    expect(await other.security).toMatchObject({
      mode: 'secure',
      agentKey: key,
      approvalTicket: ticket,
    });
  });
});
