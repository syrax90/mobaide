import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../../test/localStorageStub';
import type { Agent } from '../../api/agentRepository';
import { enrolFailureMessage } from './pairCopy';

const enrolment = vi.hoisted(
  (): { answers: boolean[]; beforeQuestion: Promise<void>; onlyReadsTheKeys: boolean } => ({
    answers: [],
    beforeQuestion: Promise.resolve(),
    onlyReadsTheKeys: false,
  }),
);

vi.mock('../../api/agentRepository', () => ({
  listAgents: (): Promise<Agent[]> =>
    Promise.resolve([
      {
        agentId: 'agent-1',
        name: 'Workstation',
        online: true,
        createdAt: '2026-12-01T10:00:00Z',
        lastSeenAt: null,
        agentVersion: null,
        agentProtocolVersion: 8,
        supportsUninstall: false,
        supportsDeviceOrders: false,
        strictMode: false,
      },
    ]),
  fetchTrustPin: () => Promise.reject(new Error('no pin')),
  claimPairing: () => Promise.reject(new Error('not used')),
}));

// The stand-in records the answer that the page gives to the question, or it
// needs only the keys of the account.
vi.mock('../../securechannel/enrol', () => ({
  enrolDevice: async (request: {
    confirmReplace: (saved: string, fresh: string) => Promise<boolean>;
  }) => {
    if (enrolment.onlyReadsTheKeys) {
      const keys = await accountDeviceKey();
      return keys.kind === 'ready'
        ? { kind: 'enrolled', fingerprint: 'a'.repeat(79) }
        : { kind: 'failed', reason: keys.reason };
    }
    await enrolment.beforeQuestion;
    const replace = await request.confirmReplace('a'.repeat(79), 'b'.repeat(79));
    enrolment.answers.push(replace);
    return { kind: 'cancelled' };
  },
}));

stubLocalStorage();
vi.stubGlobal('IDBKeyRange', IDBKeyRange);

const { useSessionStore } = await import('../../auth/sessionStore');
const { Pair } = await import('./Pair');
const { ENCRYPTION_COPY } = await import('../../securechannel/encryptionCopy');
const { SecureChannelKeyStore } = await import('../../securechannel/keyStore');
const { generateKeyPair } = await import('../../securechannel/noiseIk');
const { accountDeviceKey, activateAccount, installSecureChannelRuntime } =
  await import('../../securechannel/runtime');

const KEY = 'a1'.repeat(32);
const SECRET = 'b2'.repeat(32);

const enrolmentCode = () =>
  [
    'MOBA2',
    'https://relay.test',
    '',
    'f'.repeat(64),
    String(Math.floor(Date.now() / 1000) + 600),
    KEY,
    SECRET,
    'agent-1',
  ].join('|');

beforeEach(() => {
  enrolment.answers.length = 0;
  enrolment.beforeQuestion = Promise.resolve();
  enrolment.onlyReadsTheKeys = false;
  useSessionStore.setState({ authState: { kind: 'userOnly' } });
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  installSecureChannelRuntime(null);
  localStorage.clear();
});

function renderAndStartEnrolment() {
  const view = render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/pair']}>
        <Pair />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  enterCode();
  return view;
}

function enterCode() {
  fireEvent.change(screen.getByLabelText('Pairing code'), { target: { value: enrolmentCode() } });
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
}

describe('Pair replace-key question', () => {
  it('answers "keep the saved key" when the page goes away, so the enrolment settles', async () => {
    const view = renderAndStartEnrolment();
    fireEvent.click(await screen.findByRole('button', { name: ENCRYPTION_COPY.secureAction }));
    expect(await screen.findByText(ENCRYPTION_COPY.replaceKeyTitle)).toBeInTheDocument();
    expect(enrolment.answers).toEqual([]);

    view.unmount();

    await waitFor(() => {
      expect(enrolment.answers).toEqual([false]);
    });
  });

  it('answers "keep the saved key" for a question that comes after the page went away', async () => {
    let ask: () => void = () => undefined;
    enrolment.beforeQuestion = new Promise<void>((resolve) => {
      ask = resolve;
    });
    const view = renderAndStartEnrolment();
    fireEvent.click(await screen.findByRole('button', { name: ENCRYPTION_COPY.secureAction }));

    view.unmount();
    ask();

    await waitFor(() => {
      expect(enrolment.answers).toEqual([false]);
    });
  });
});

describe('Pair with keys that the browser could not read', () => {
  it('reads the keys again for the next code', async () => {
    enrolment.onlyReadsTheKeys = true;
    const store = new SecureChannelKeyStore(new IDBFactory());
    const deviceKey = await generateKeyPair();
    vi.spyOn(store, 'deviceKey')
      .mockRejectedValueOnce(new Error('disk'))
      .mockResolvedValue(deviceKey);
    installSecureChannelRuntime({
      keyStore: store,
      userId: () => 'user-1',
      x25519Supported: () => Promise.resolve(true),
    });
    activateAccount('user-1');

    renderAndStartEnrolment();
    fireEvent.click(await screen.findByRole('button', { name: ENCRYPTION_COPY.secureAction }));
    expect(await screen.findByText(enrolFailureMessage('keysUnreadable'))).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    enterCode();
    fireEvent.click(await screen.findByRole('button', { name: ENCRYPTION_COPY.secureAction }));

    expect(await screen.findByRole('heading', { name: /is secured$/ })).toBeInTheDocument();
  });
});
