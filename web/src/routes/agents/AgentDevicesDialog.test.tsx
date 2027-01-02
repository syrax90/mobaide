import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Agent } from '../../api/agentRepository';
import type { SecureDeviceList, SecureSettings } from '../../securechannel/deviceManagement';
import { DEVICE_LIST_COPY } from '../../securechannel/encryptionCopy';
import { AgentDevicesDialog } from './AgentDevicesDialog';

/**
 * The question before strict mode goes on (PROTOCOL.md "Secure channel strict
 * mode"): while the computer allows browsers it offers to refuse them in the
 * same order, checked by default.
 */
const computer = vi.hoisted(() => ({
  list: null as SecureDeviceList | null,
  /** The strict mode orders that went out. */
  orders: [] as { agentId: string; refuseBrowsers: boolean | undefined }[],
}));

vi.mock('../../realtime/useAgentEvents', () => ({
  useAgentEvents: () => undefined,
}));

vi.mock('../../securechannel/encryptionState', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../securechannel/encryptionState')>()),
  useAgentEncryption: () => ({ kind: 'encrypted', fingerprint: 'aaaa bbbb' }),
  isBlockingEncryption: () => false,
}));

vi.mock('./AgentEncryption', () => ({
  AgentEncryptionDetails: () => null,
  useApprovalDialog: () => ({ open: () => undefined, dialog: null }),
}));

vi.mock('../../api/deviceRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/deviceRepository')>()),
  listDevices: () => Promise.resolve([]),
}));

vi.mock('../../securechannel/deviceManagement', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../securechannel/deviceManagement')>()),
  listSecureDevices: (): Promise<SecureDeviceList> =>
    computer.list === null ? Promise.reject(new Error('no list')) : Promise.resolve(computer.list),
  turnOnStrictMode: (
    agentId: string,
    options: { refuseBrowsers?: boolean } = {},
  ): Promise<SecureSettings> => {
    computer.orders.push({ agentId, refuseBrowsers: options.refuseBrowsers });
    const kept = { strictMode: true, refuseBrowsers: options.refuseBrowsers === true };
    if (computer.list !== null) computer.list = { ...computer.list, ...kept };
    return Promise.resolve(kept);
  },
}));

const AGENT: Agent = {
  agentId: 'a1',
  name: 'laptop',
  online: true,
  createdAt: '2026-11-01T00:00:00Z',
  lastSeenAt: null,
  agentVersion: null,
  agentProtocolVersion: null,
  supportsDeviceOrders: true,
  strictMode: false,
};

// With a phone on the list, the offer to refuse browsers starts checked.
const listWith = (refuseBrowsers: boolean, strictMode = false): SecureDeviceList => ({
  devices: [
    {
      deviceKey: 'b'.repeat(64),
      name: 'Pixel 8',
      platform: 'android',
      deviceId: '',
      addedAt: '',
      addedBy: 'pairing',
      approvedBy: null,
      lastSeenAt: null,
    },
  ],
  refuseBrowsers,
  strictMode,
  thisDevice: 'a'.repeat(64),
});

let client: QueryClient;

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  computer.orders = [];
});

afterEach(() => {
  cleanup();
  client.clear();
});

function renderDialog(): void {
  render(
    <QueryClientProvider client={client}>
      <AgentDevicesDialog agent={AGENT} onClose={() => undefined} />
    </QueryClientProvider>,
  );
}

async function askToTurnStrictModeOn(): Promise<void> {
  renderDialog();
  fireEvent.click(await screen.findByRole('checkbox', { name: DEVICE_LIST_COPY.strictMode }));
  await screen.findByRole('heading', { name: DEVICE_LIST_COPY.strictOnTitle });
}

async function confirm(): Promise<void> {
  // "Turn on", or "Turn on and disconnect this browser" while browsers are refused too.
  const turnOn = screen.getByRole('button', {
    name: new RegExp(`^${DEVICE_LIST_COPY.strictOnConfirm}`),
  });
  await waitFor(() => {
    expect(turnOn).toBeEnabled();
  });
  fireEvent.click(turnOn);
  await waitFor(() => {
    expect(computer.orders).toHaveLength(1);
  });
}

describe('AgentDevicesDialog strict mode question', () => {
  it.each([
    ['kept checked', false, true],
    ['unchecked', true, false],
  ])('while browsers are allowed, offers to refuse them, checked by default, and sends the choice (%s)', async (_case, uncheck, refuseBrowsers) => {
    computer.list = listWith(false);
    await askToTurnStrictModeOn();

    const choice = screen.getByRole('checkbox', { name: DEVICE_LIST_COPY.strictOnRefuseBrowsers });
    expect(choice).toBeChecked();
    if (uncheck) fireEvent.click(choice);
    await confirm();

    expect(computer.orders).toEqual([{ agentId: AGENT.agentId, refuseBrowsers }]);
  });

  it('offers no choice when the computer refuses browsers already', async () => {
    computer.list = listWith(true);
    await askToTurnStrictModeOn();

    expect(
      screen.queryByRole('checkbox', { name: DEVICE_LIST_COPY.strictOnRefuseBrowsers }),
    ).toBeNull();
    await confirm();

    expect(computer.orders).toEqual([{ agentId: AGENT.agentId, refuseBrowsers: false }]);
  });

  it('goes on, stays on, and names the command that turns it off at the computer', async () => {
    computer.list = listWith(true);
    await askToTurnStrictModeOn();
    expect(screen.getByText(DEVICE_LIST_COPY.strictModeOffAtComputer)).toBeInTheDocument();
    await confirm();

    const toggle = screen.getByRole('checkbox', { name: DEVICE_LIST_COPY.strictMode });
    await waitFor(() => {
      expect(toggle).toBeChecked();
    });
    expect(toggle).toBeDisabled();
  });

  it('cannot be turned off here once it is on', async () => {
    computer.list = listWith(false, true);
    renderDialog();

    const toggle = await screen.findByRole('checkbox', { name: DEVICE_LIST_COPY.strictMode });
    expect(toggle).toBeChecked();
    expect(toggle).toBeDisabled();
    expect(
      screen.getByText(DEVICE_LIST_COPY.strictModeOffAtComputer, { exact: false }),
    ).toHaveTextContent('mobaide-agent mode compatible');
    fireEvent.click(toggle);
    expect(screen.queryByRole('heading', { name: DEVICE_LIST_COPY.strictOnTitle })).toBeNull();
    expect(computer.orders).toEqual([]);
  });
});
