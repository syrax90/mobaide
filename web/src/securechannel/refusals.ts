/**
 * The answers that this client makes itself when the secure channel does not
 * let an agent API call through. The state of the computer already says why,
 * with its action, so such an answer must not also show as "agent is offline".
 *
 * A leaf module: the query client reads it, and it must import nothing that
 * holds app state.
 */
import { isApiError } from '../api/errors';
import type { BlockedReason } from './runtime';

export const BLOCKED_DETAIL: Readonly<Record<BlockedReason, string>> = {
  keysUnreadable: 'Cannot read the encryption keys on this device.',
  browserUnsupported: 'Update your browser to connect to this computer.',
  signedOut: 'Not signed in',
  otherAccount: 'This computer is secured by another account on this device.',
  invalidAgent: 'The agent ID is not valid.',
  notReady: 'The encryption keys are not loaded yet.',
};

export const DEVICE_REMOVED_DETAIL = 'This device was removed from this computer.';

/** The open result `browsers_refused`: the agent refuses browsers. */
export const BROWSERS_REFUSED_DETAIL = 'This computer does not accept browsers.';

/** The handshake failed: the agent is there, but it did not prove the pinned key. */
export const KEY_NOT_PROVED_DETAIL = 'This computer did not prove its key.';

const REFUSAL_DETAILS: ReadonlySet<string> = new Set([
  ...Object.values(BLOCKED_DETAIL),
  DEVICE_REMOVED_DETAIL,
  BROWSERS_REFUSED_DETAIL,
  KEY_NOT_PROVED_DETAIL,
]);

/** Whether an error is a `503` that the secure channel of this client made. */
export function isEncryptionRefusal(error: unknown): boolean {
  return (
    isApiError(error) &&
    error.status === 503 &&
    typeof error.detail === 'string' &&
    REFUSAL_DETAILS.has(error.detail)
  );
}
