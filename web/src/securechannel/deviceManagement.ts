/**
 * The device list of one agent and the orders that change it (PROTOCOL.md
 * "Secure channel device management"). These paths exist only on the request
 * channel: a computer without a pinned key gets none of them, and an agent
 * older than this step answers `404`.
 */
import { ApiError } from '../api/errors';
import { isValidDeviceId } from './deviceLink';
import { ORDER_PATHS } from './orderQueue';
import { sendOrder, type OrderResult } from './orders';
import { isAgentAnswer, randomRequestId, type AgentResponse } from './requestChannel';
import { sendAgentRequest } from './requestTransport';
import { accountDeviceKey } from './runtime';

export const SECURE_DEVICES_PATH = ORDER_PATHS.add;
export const SECURE_SETTINGS_PATH = '/api/secure/settings';

const HEX_KEY_PATTERN = /^[0-9a-f]{64}$/;

export interface SecureDevice {
  deviceKey: string;
  name: string;
  platform: string;
  deviceId: string;
  addedAt: string;
  /** `pairing` or `approval`. */
  addedBy: string;
  /** For `approval`: the device key of the device that gave the order. */
  approvedBy: string | null;
  lastSeenAt: string | null;
}

export interface SecureDeviceList {
  devices: SecureDevice[];
  refuseBrowsers: boolean;
  /**
   * The mode (PROTOCOL.md "Secure channel strict mode"). `null`: an agent from
   * before strict mode sent no `strict_mode` key, so the client shows no switch
   * and never sends one.
   */
  strictMode: boolean | null;
  /** The device key of this device, as the agent knows it. */
  thisDevice: string;
}

/** A browser asked to turn strict mode off: only a phone or the computer can. */
export const BROWSERS_CANNOT_WEAKEN = 'browsers_cannot_weaken';

function detailOf(body: unknown): string | null {
  if (typeof body !== 'object' || body === null) return null;
  const { detail } = body as { detail?: unknown };
  return typeof detail === 'string' ? detail : null;
}

/** An answer that is not a success, in the shape of the other API errors. */
function orderError(response: AgentResponse): ApiError {
  const detail = detailOf(response.body);
  return new ApiError({
    status: response.status,
    message: detail ?? `Request failed (${String(response.status)})`,
    code: detail,
    retryAfterSeconds: null,
    detail,
    body: response.body,
  });
}

/** `404`: the agent is older than device management. */
export function isOlderAgentError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}

function asSecureDevice(value: unknown): SecureDevice | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  const optionalText = (field: unknown): string | null =>
    typeof field === 'string' ? field : null;
  if (
    typeof row.device_key !== 'string' ||
    !HEX_KEY_PATTERN.test(row.device_key) ||
    typeof row.name !== 'string' ||
    typeof row.platform !== 'string' ||
    typeof row.added_by !== 'string'
  ) {
    return null;
  }
  return {
    deviceKey: row.device_key,
    name: row.name,
    platform: row.platform,
    deviceId: optionalText(row.device_id) ?? '',
    addedAt: optionalText(row.added_at) ?? '',
    addedBy: row.added_by,
    approvedBy: optionalText(row.approved_by),
    lastSeenAt: optionalText(row.last_seen_at),
  };
}

export async function listSecureDevices(agentId: string): Promise<SecureDeviceList> {
  const response = await sendAgentRequest(agentId, { method: 'GET', path: SECURE_DEVICES_PATH });
  if (response.status !== 200) throw orderError(response);
  const body = response.body as Record<string, unknown> | null | undefined;
  const devices = Array.isArray(body?.devices) ? (body.devices as unknown[]) : [];
  return {
    devices: devices.map(asSecureDevice).filter((device) => device !== null),
    refuseBrowsers: body?.refuse_browsers === true,
    strictMode: typeof body?.strict_mode === 'boolean' ? body.strict_mode : null,
    thisDevice: typeof body?.this_device === 'string' ? body.this_device : '',
  };
}

/** Unix seconds on this device's clock, for `ordered_at`: when the user gave the order. */
export function orderedAtNow(): number {
  return Math.floor(Date.now() / 1000);
}

/**
 * What one remove order did, on one computer (PROTOCOL.md "Secure channel order
 * queue"). `queued`: the order waits, and goes when the computer is back.
 */
export type RemoveOutcome =
  | { kind: 'sent' }
  | { kind: 'queued' }
  /** The order had to wait, but the queue is full: it was not saved. */
  | { kind: 'notSaved' }
  /** The agent refused it; `olderAgent` for a `404`. */
  | { kind: 'refused'; olderAgent: boolean; detail: string | null };

function removeOutcome(result: OrderResult): RemoveOutcome {
  switch (result.kind) {
    case 'queued':
      return { kind: 'queued' };
    case 'notSaved':
      return { kind: 'notSaved' };
    case 'updateComputer':
      return { kind: 'refused', olderAgent: true, detail: null };
    case 'answered': {
      const { response } = result;
      if (response.status >= 200 && response.status < 300) return { kind: 'sent' };
      const detail = detailOf(response.body);
      // The same request ID ran already.
      if (response.status === 409 && detail === 'duplicate_request') return { kind: 'sent' };
      return {
        kind: 'refused',
        olderAgent: response.status === 404,
        detail,
      };
    }
  }
}

/**
 * Remove one device key from this agent's list. Like every remove order, it
 * waits in the queue when it gets no answer, or an answer that keeps it. No
 * capability gate here: the agent served this list, so it takes orders.
 * `deviceName` (the name of that record) names a waiting order.
 */
export async function removeSecureDevice(
  agentId: string,
  deviceKey: string,
  orderedAt: number,
  online: boolean,
  deviceName?: string | null,
): Promise<RemoveOutcome> {
  if (!HEX_KEY_PATTERN.test(deviceKey) || !Number.isSafeInteger(orderedAt)) {
    throw new RangeError('device_key or ordered_at has a wrong form');
  }
  return removeOutcome(
    await sendOrder(
      agentId,
      ORDER_PATHS.remove,
      { device_key: deviceKey, ordered_at: orderedAt },
      online,
      undefined,
      deviceName,
    ),
  );
}

/**
 * The settings order (`PUT /api/secure/settings`). Never queued: a failure
 * throws, the switch shows the agent's value again, and the caller says why.
 * Answers with the body that the agent keeps.
 */
async function putSecureSettings(
  agentId: string,
  settings: { refuse_browsers: boolean } | { strict_mode: boolean; refuse_browsers?: true },
): Promise<{ refuse_browsers?: unknown; strict_mode?: unknown } | null | undefined> {
  const response = await sendAgentRequest(agentId, {
    method: 'PUT',
    path: SECURE_SETTINGS_PATH,
    body: settings,
    requestId: randomRequestId(),
  });
  // Only the agent's own answer counts; a response that this client made is
  // reported as no answer.
  if (!isAgentAnswer(response)) throw orderError({ status: 503, body: response.body });
  if (response.status !== 200) throw orderError(response);
  return response.body as { refuse_browsers?: unknown; strict_mode?: unknown } | null | undefined;
}

/** The browser setting. Answers with the value that the agent keeps. */
export async function setRefuseBrowsers(agentId: string, refuse: boolean): Promise<boolean> {
  const body = await putSecureSettings(agentId, { refuse_browsers: refuse });
  return body?.refuse_browsers === true;
}

/** The two settings, as the agent keeps them after an order. */
export interface SecureSettings {
  refuseBrowsers: boolean;
  strictMode: boolean;
}

/**
 * The mode (PROTOCOL.md "Secure channel strict mode"). Only for an agent whose
 * device list has `strict_mode`: an older agent refuses a body without
 * `refuse_browsers`. A browser that turns it off gets `403`
 * `browsers_cannot_weaken`. `refuseBrowsers` adds `"refuse_browsers": true`
 * to the same order. Answers with the values that the agent keeps.
 */
export async function setStrictMode(
  agentId: string,
  strict: boolean,
  options: { refuseBrowsers?: boolean } = {},
): Promise<SecureSettings> {
  const body = await putSecureSettings(
    agentId,
    options.refuseBrowsers === true
      ? { strict_mode: strict, refuse_browsers: true }
      : { strict_mode: strict },
  );
  return { refuseBrowsers: body?.refuse_browsers === true, strictMode: body?.strict_mode === true };
}

/** The agent refused to turn strict mode off for this browser. */
export function isBrowsersCannotWeakenError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403 && error.detail === BROWSERS_CANNOT_WEAKEN;
}

/**
 * The agents that this device has a pinned key for under the signed-in
 * account, or `null` when the key store cannot be read.
 */
export async function accountPinnedAgentIds(): Promise<string[] | null> {
  const keys = await accountDeviceKey();
  if (keys.kind === 'unavailable') return null;
  try {
    return [...(await keys.store.pinnedAgentKeys(keys.userId)).keys()];
  } catch {
    return null;
  }
}

/** `notPinned`: this device has no pinned key for the computer, so no order went out. */
export type AccountRemoveOutcome = RemoveOutcome | { kind: 'notPinned' };

export interface ComputerRemoval<T> {
  computer: T;
  outcome: AccountRemoveOutcome;
}

/** Whether every computer of the report removed the device. */
export function removedEverywhere(results: readonly ComputerRemoval<unknown>[]): boolean {
  return results.every(({ outcome }) => outcome.kind === 'sent');
}

/**
 * The user removed a device from the account: each computer that this device
 * has a pinned key for under the account gets a remove order with its device
 * ID, now or from the queue, with one result for each computer. Each agent ID
 * once, also when the relay's list names it twice. Not for this device's own
 * ID: the order would cut this device off when the queue sends it later.
 *
 * A computer that can use the secure channel (`canSecure`) and has no pinned
 * key here, also when the keys cannot be read, gets no order and the result
 * `notPinned`: it can still list the device.
 *
 * `deviceName` (the name in the account's device list) names a waiting order.
 */
export async function orderAccountDeviceRemoval<
  T extends { agentId: string; online: boolean; supportsDeviceOrders?: boolean; canSecure?: boolean },
>(
  deviceId: string,
  ownDeviceId: string,
  computers: readonly T[],
  orderedAt: number,
  deviceName?: string | null,
): Promise<ComputerRemoval<T>[]> {
  const target = deviceId.toLowerCase();
  if (target === ownDeviceId.toLowerCase() || !isValidDeviceId(target)) return [];
  const pinned = new Set((await accountPinnedAgentIds()) ?? []);
  const once = new Map<string, T>();
  for (const computer of computers) {
    if (
      (pinned.has(computer.agentId) || computer.canSecure === true) &&
      !once.has(computer.agentId)
    ) {
      once.set(computer.agentId, computer);
    }
  }
  return Promise.all(
    [...once.values()].map(async (computer): Promise<ComputerRemoval<T>> => {
      if (!pinned.has(computer.agentId)) return { computer, outcome: { kind: 'notPinned' } };
      try {
        const result = await sendOrder(
          computer.agentId,
          ORDER_PATHS.remove,
          { device_id: target, ordered_at: orderedAt },
          computer.online,
          computer.supportsDeviceOrders,
          deviceName,
        );
        return { computer, outcome: removeOutcome(result) };
      } catch {
        return { computer, outcome: { kind: 'refused', olderAgent: false, detail: null } };
      }
    }),
  );
}
