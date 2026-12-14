/**
 * The relay routes of a device approval (PROTOCOL.md "Secure channel device
 * approval"). The relay keeps each link 10 minutes, in memory. It carries the
 * sealed agent keys but never a key in the clear: nothing here reads or
 * writes one.
 */
import { isValidLinkId } from '../securechannel/deviceLink';
import { relayClient } from './clients';
import { ApiError, toApiError } from './errors';

export interface DeviceLinkStart {
  linkId: string;
  /** Unix seconds. */
  expiresAt: number;
}

export type DeviceLinkState = { status: 'waiting' } | { status: 'ready'; sealed: string };

function malformed(status: number): ApiError {
  return new ApiError({
    status,
    message: 'The server sent a link that is not valid.',
    code: null,
    retryAfterSeconds: null,
    detail: null,
  });
}

/** The new device starts a link. */
export async function startDeviceLink(): Promise<DeviceLinkStart> {
  const { data, error, response } = await relayClient.POST('/api/device-links', {});
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  if (!isValidLinkId(data.link_id) || !Number.isSafeInteger(data.expires_at)) {
    throw malformed(response.status);
  }
  return { linkId: data.link_id, expiresAt: data.expires_at };
}

/** The new device asks for the sealed keys. A `404` means that the link expired. */
export async function readDeviceLink(linkId: string): Promise<DeviceLinkState> {
  const { data, error, response } = await relayClient.GET('/api/device-links/{link_id}', {
    params: { path: { link_id: linkId } },
  });
  if (error !== undefined || data === undefined) throw toApiError(response, error);
  if (data.status === 'ready' && typeof data.sealed === 'string') {
    return { status: 'ready', sealed: data.sealed };
  }
  return { status: 'waiting' };
}

/** The approving device leaves the sealed keys, once. */
export async function sealDeviceLink(linkId: string, sealed: string): Promise<void> {
  const { error, response } = await relayClient.PUT('/api/device-links/{link_id}', {
    params: { path: { link_id: linkId } },
    body: { sealed },
  });
  if (error !== undefined) throw toApiError(response, error);
}

/** The new device is done with the link, or the user cancelled. Best effort. */
export async function deleteDeviceLink(linkId: string): Promise<void> {
  try {
    await relayClient.DELETE('/api/device-links/{link_id}', {
      params: { path: { link_id: linkId } },
    });
  } catch {
    // The link expires by itself within 10 minutes.
  }
}
