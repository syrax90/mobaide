import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { SecureChannelKeyStore } from '../../securechannel/keyStore';
import { stubWebStorage } from '../../test/localStorageStub';

// Before importing anything that captures either global.
stubWebStorage('sessionStorage');
stubWebStorage('localStorage');

const deleted = vi.hoisted(() => ({
  modes: [] as string[],
  answer: (): Promise<void> => Promise.resolve(),
}));

vi.mock('../../api/authRepository', () => ({
  deleteAccount: (request: { mode: string }) => {
    deleted.modes.push(request.mode);
    return deleted.answer();
  },
  deleteAccountMessage: () => 'failed',
}));

// Keeps the panel off the network and off react-query: with no server info
// there is no Google or Apple re-auth button, and the password path is the one
// every account has.
vi.mock('../../api/useServerInfo', () => ({
  useServerInfo: () => ({ data: undefined }),
}));

const { useSessionStore } = await import('../../auth/sessionStore');
const { installSecureChannelRuntime } = await import('../../securechannel/runtime');
const { DeleteAccountPanel } = await import('./DeleteAccountPanel');

const EMAIL = 'dev@example.com';

const session = {
  accessToken: 'access-1',
  userId: 'user-1',
  email: EMAIL,
  role: 'viewer',
  scheduledDeletionAt: null,
};

/** Walk the `explain -> reauthPassword -> confirmEmail` machine. */
function reachConfirmStep(): void {
  fireEvent.click(screen.getByRole('button', { name: 'Continue with password' }));
  fireEvent.change(screen.getByLabelText('Current password'), {
    target: { value: 'hunter2' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Next' }));
  fireEvent.change(screen.getByLabelText('Confirm your email address'), {
    target: { value: EMAIL },
  });
}

/** The accounts whose encryption keys this browser deleted. */
let deletedKeys: string[] = [];

beforeEach(() => {
  deleted.modes = [];
  deleted.answer = () => Promise.resolve();
  deletedKeys = [];
  installSecureChannelRuntime({
    keyStore: {
      deleteAccount: (userId: string) => {
        deletedKeys.push(userId);
        return Promise.resolve();
      },
      hasAccountKeys: () => Promise.resolve(false),
    } as unknown as SecureChannelKeyStore,
    userId: () => useSessionStore.getState().session?.userId ?? null,
    x25519Supported: () => Promise.resolve(false),
  });
  vi.stubGlobal(
    'fetch',
    vi.fn(
      (url: string): Promise<Response> =>
        Promise.resolve({ status: 204, ok: true, url } as unknown as Response),
    ),
  );
  useSessionStore.setState({
    authState: { kind: 'userOnly' },
    session,
    lastInvalidation: null,
  } as never);
  render(<DeleteAccountPanel email={EMAIL} onClose={() => undefined} />);
});

afterEach(() => {
  cleanup();
  installSecureChannelRuntime(null);
});

describe('DeleteAccountPanel sign-out reason', () => {
  it('tells the login screen about the grace window after a scheduled deletion', async () => {
    // Scheduling signs the user out everywhere; without a reason carrying a
    // notice, the last thing they see is a bare login form and no hint that the
    // grace window is the way back.
    reachConfirmStep();

    fireEvent.click(screen.getByRole('button', { name: 'Schedule deletion' }));

    await waitFor(() => {
      expect(useSessionStore.getState().lastInvalidation).toBe('deletionScheduled');
    });
    expect(deleted.modes).toEqual(['scheduled']);
  });

  it('signs out silently after an immediate deletion', async () => {
    // There is no grace window to tell the user about: "sign in again to cancel"
    // would send them at an account that no longer exists.
    fireEvent.click(screen.getByRole('radio', { name: /Delete immediately/ }));
    reachConfirmStep();

    fireEvent.click(screen.getByRole('button', { name: 'Delete immediately' }));

    await waitFor(() => {
      expect(useSessionStore.getState().lastInvalidation).toBe('manual');
    });
    expect(deleted.modes).toEqual(['immediate']);
  });
});

describe('the encryption keys of a deleted account', () => {
  it.each([
    ['scheduled', 'Schedule deletion'],
    ['immediate', 'Delete immediately'],
  ])('leave this browser after the server accepted the %s deletion', async (mode, button) => {
    if (mode === 'immediate') {
      fireEvent.click(screen.getByRole('radio', { name: /Delete immediately/ }));
    }
    reachConfirmStep();

    fireEvent.click(screen.getByRole('button', { name: button }));

    await waitFor(() => {
      expect(deletedKeys).toEqual(['user-1']);
    });
  });

  it('leave it also when the 4010 close ended the session before the answer', async () => {
    deleted.answer = () => {
      useSessionStore.getState().invalidateUserSession('accountRemoved');
      // The close code alone deletes nothing.
      expect(deletedKeys).toEqual([]);
      return Promise.resolve();
    };
    reachConfirmStep();

    fireEvent.click(screen.getByRole('button', { name: 'Schedule deletion' }));

    await waitFor(() => {
      expect(deletedKeys).toEqual(['user-1']);
    });
  });

  it('stay when the server refused the deletion', async () => {
    deleted.answer = () => Promise.reject(new Error('wrong password'));
    reachConfirmStep();

    fireEvent.click(screen.getByRole('button', { name: 'Schedule deletion' }));

    await screen.findByText('failed');
    expect(deletedKeys).toEqual([]);
    expect(useSessionStore.getState().session).not.toBeNull();
  });
});
