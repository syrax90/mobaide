import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubWebStorage } from '../../test/localStorageStub';
import type { UserSession } from '../../auth/sessionTransport';

// Before importing anything that captures either global.
stubWebStorage('sessionStorage');
stubWebStorage('localStorage');

const server = vi.hoisted((): {
  email: string;
  loginNeedsVerification: boolean;
  session: UserSession;
} => ({
  email: 'new@example.com',
  loginNeedsVerification: false,
  session: {
    accessToken: 'access-1',
    userId: 'user-1',
    email: 'new@example.com',
    role: 'viewer',
    scheduledDeletionAt: null,
  },
}));

vi.mock('../../api/authRepository', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/authRepository')>();
  return {
    ...actual,
    register: () => Promise.resolve({ kind: 'verificationRequired', email: server.email }),
    login: () =>
      server.loginNeedsVerification
        ? Promise.reject(new actual.VerificationRequiredError(server.email))
        : Promise.resolve({ kind: 'session', session: server.session }),
    verifyEmail: () => Promise.resolve({ kind: 'session', session: server.session }),
    forgotPassword: () => Promise.resolve(),
    resetPassword: () => Promise.resolve(),
  };
});

// No server info: each screen renders its password form alone, with no Google
// or Apple button and no network call behind either.
vi.mock('../../api/useServerInfo', () => ({
  useServerInfo: () => ({ data: undefined }),
}));

const { useSessionStore } = await import('../../auth/sessionStore');
const { resetSessionTransport } = await import('../../auth/sessionTransport');
const { RequireAnonymous } = await import('../../app/guards');
const { ForgotPassword } = await import('./ForgotPassword');
const { Login } = await import('./Login');
const { Register } = await import('./Register');
const { ResetPassword } = await import('./ResetPassword');
const { VerifyEmail } = await import('./VerifyEmail');

/** What the pairing link stashes before it sends a signed-out visitor to sign in. */
const NEXT = '?next=%2Fpair';

function Probe() {
  const { pathname, search } = useLocation();
  return <span data-testid="location">{`${pathname}${search}`}</span>;
}

const currentLocation = (): string | null => screen.getByTestId('location').textContent;

const expectLocation = async (expected: string): Promise<void> => {
  await waitFor(() => {
    expect(currentLocation()).toBe(expected);
  });
};

function renderAuth(pathname: string, state: unknown = null): void {
  render(
    <MemoryRouter initialEntries={[{ pathname, search: NEXT, state }]}>
      <Probe />
      <Routes>
        <Route element={<RequireAnonymous />}>
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          <Route path="/forgot-password" element={<ForgotPassword />} />
          <Route path="/reset-password" element={<ResetPassword />} />
        </Route>
        <Route path="*" element={<p>landed</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

const type = (label: string, value: string): void => {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
};

const click = (name: string): void => {
  fireEvent.click(screen.getByRole('button', { name }));
};

const follow = (name: string): void => {
  fireEvent.click(screen.getByRole('link', { name }));
};

function signIn(): void {
  type('Email', server.email);
  type('Password', 'password-1');
  click('Sign In');
}

async function enterEmailCode(): Promise<void> {
  await expectLocation(`/verify-email${NEXT}`);
  type('Verification code', '123456');
  click('Verify');
}

beforeEach(() => {
  resetSessionTransport();
  sessionStorage.clear();
  localStorage.clear();
  server.loginNeedsVerification = false;
  useSessionStore.setState({
    authState: { kind: 'unauthenticated' },
    session: null,
    lastInvalidation: null,
  } as never);
});

afterEach(cleanup);

// `useAfterAuth` reads `next` from the screen where sign-in ends. A pairing
// link lands on /login, so every step between the auth screens has to carry
// the query, or the pairing confirm never shows.
describe('the pairing return across the auth screens', () => {
  it('brings a new user back to /pair after sign-up and the email code', async () => {
    renderAuth('/login');

    follow('Create one');
    expect(currentLocation()).toBe(`/register${NEXT}`);
    type('Email', server.email);
    type('Password', 'password-1');
    type('Confirm Password', 'password-1');
    click('Create Account');
    await enterEmailCode();

    await expectLocation('/pair');
  });

  it('brings back a user whose sign-in needs the email code first', async () => {
    server.loginNeedsVerification = true;
    renderAuth('/login');

    signIn();
    await enterEmailCode();

    await expectLocation('/pair');
  });

  it('brings back a user who resets the password on the way', async () => {
    renderAuth('/login');

    follow('Forgot password?');
    expect(currentLocation()).toBe(`/forgot-password${NEXT}`);
    type('Email', server.email);
    click('Send reset code');
    await expectLocation(`/reset-password${NEXT}`);
    type('Reset code', '123456');
    type('New password', 'password-2');
    type('Confirm new password', 'password-2');
    click('Reset password');
    await expectLocation(`/login${NEXT}`);
    signIn();

    await expectLocation('/pair');
  });

  it.each([
    { from: '/register', state: null, link: 'Sign in', to: '/login' },
    { from: '/forgot-password', state: null, link: 'Back to sign in', to: '/login' },
    {
      from: '/verify-email',
      state: { email: 'new@example.com' },
      link: 'Use a different email',
      to: '/register',
    },
    {
      from: '/reset-password',
      state: { email: 'new@example.com' },
      link: 'Back to sign in',
      to: '/login',
    },
    // Reached with no email (a reload): the screen sends the user one step back.
    { from: '/verify-email', state: null, link: null, to: '/login' },
    { from: '/reset-password', state: null, link: null, to: '/forgot-password' },
  ])('keeps the query from $from to $to (link: $link)', ({ from, state, link, to }) => {
    renderAuth(from, state);

    if (link !== null) follow(link);

    expect(currentLocation()).toBe(`${to}${NEXT}`);
  });
});
