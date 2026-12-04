import { afterEach, describe, expect, it } from 'vitest';
import { ApiError } from '../api/errors';
import {
  BLOCKED_DETAIL,
  DEVICE_REMOVED_DETAIL,
  KEY_NOT_PROVED_DETAIL,
} from '../securechannel/refusals';
import { useToastStore } from '../stores/toastStore';
import { queryClient } from './queryClient';

// A 4xx, so the production `retry` settles the query on its first failure.
const refused = new ApiError({
  status: 409,
  message: 'relay refused',
  code: null,
  retryAfterSeconds: null,
  detail: null,
});

const toasts = (): string[] => useToastStore.getState().toasts.map((toast) => toast.message);

afterEach(() => {
  queryClient.clear();
  useToastStore.setState({ toasts: [] });
});

describe('queryClient error toast', () => {
  it('announces a failed query by its API message', async () => {
    await expect(
      queryClient.fetchQuery({ queryKey: ['loud'], queryFn: () => Promise.reject(refused) }),
    ).rejects.toBe(refused);

    expect(toasts()).toEqual(['relay refused']);
  });

  // The encryption state of the computer is on screen with its action. A
  // toast would repeat it, or call a computer that is online "offline".
  it('stays quiet for a call that the secure channel of this client refused', async () => {
    const unavailable = (detail: string) =>
      new ApiError({ status: 503, message: detail, code: null, retryAfterSeconds: null, detail });
    const fail = (error: ApiError) =>
      queryClient
        .fetchQuery({ queryKey: [error.message], queryFn: () => Promise.reject(error), retry: false })
        .catch(() => undefined);

    for (const detail of [
      BLOCKED_DETAIL.keysUnreadable,
      BLOCKED_DETAIL.otherAccount,
      BLOCKED_DETAIL.notReady,
      DEVICE_REMOVED_DETAIL,
      KEY_NOT_PROVED_DETAIL,
    ]) {
      await fail(unavailable(detail));
    }
    expect(toasts()).toEqual([]);

    // A relay that says the agent is offline is still announced.
    await fail(unavailable('Agent is offline'));
    expect(toasts()).toEqual(['Agent is offline']);
  });

  it('stays quiet for a query that renders its own failure inline', async () => {
    // `meta.silent` is the opt-out for a surface on the top layer, where the
    // toast viewport paints underneath and would never be seen.
    await expect(
      queryClient.fetchQuery({
        queryKey: ['silent'],
        queryFn: () => Promise.reject(refused),
        meta: { silent: true },
      }),
    ).rejects.toBe(refused);

    expect(toasts()).toEqual([]);
  });
});
