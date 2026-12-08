/**
 * The new device (PROTOCOL.md "Secure channel device approval", steps of the
 * new device): start a link, show the approval code, wait for the sealed agent
 * keys, open them with the link secret, and pin each key.
 *
 * The link secret lives in memory only, in the `PendingLink` of the screen
 * that shows the code. An agent key is taken only from a value that opened
 * with that secret and passed every rule.
 */
import { isApiError } from '../api/errors';
import {
  deleteDeviceLink,
  readDeviceLink,
  startDeviceLink,
} from '../api/deviceLinkRepository';
import { DEVICE_PLATFORM, getDeviceId, getDeviceName } from '../auth/deviceIdentity';
import {
  encodeApprovalCode,
  newLinkSecret,
  openLinkedAgents,
  type LinkedAgents,
} from './deviceLink';
import { bytesToHex, keyFingerprint, keyFromHex } from './keyFingerprint';
import type { Bytes } from './noiseIk';
import {
  accountDeviceKey,
  forgetAgentFaults,
  markApprovalPending,
  pinEnrolledAgent,
} from './runtime';
import { cleanDeviceName } from './secureChannel';

/** Why this device cannot use its key store now. */
export type KeysUnavailable = 'signedOut' | 'browserUnsupported' | 'keysUnreadable';

export interface PendingLink {
  linkId: string;
  /** Unix seconds. */
  expiresAt: number;
  /** The `MOBAD` text. It holds the link secret: show it, copy it on request, never log it. */
  code: string;
  userId: string;
  deviceKey: Bytes;
  linkSecret: Bytes;
}

export type StartLinkResult =
  | { kind: 'started'; link: PendingLink }
  | { kind: 'keysUnavailable'; reason: KeysUnavailable }
  /** The account has 5 links that wait. */
  | { kind: 'tooMany' }
  | { kind: 'failed' };

/** Steps 1 and 2: the device key must be readable; then a link and a new secret. */
export async function startLink(): Promise<StartLinkResult> {
  const keys = await accountDeviceKey();
  if (keys.kind === 'unavailable') return { kind: 'keysUnavailable', reason: keys.reason };
  let created: { linkId: string; expiresAt: number };
  try {
    created = await startDeviceLink();
  } catch (error) {
    return isApiError(error) && error.status === 429 ? { kind: 'tooMany' } : { kind: 'failed' };
  }
  const linkSecret = newLinkSecret();
  const deviceKey = keys.deviceKey.publicKey;
  const code = encodeApprovalCode({
    linkId: created.linkId,
    expUnix: created.expiresAt,
    deviceKey: bytesToHex(deviceKey),
    linkSecret: bytesToHex(linkSecret),
    deviceId: getDeviceId(),
    platform: DEVICE_PLATFORM,
    name: cleanDeviceName(getDeviceName()),
  });
  return {
    kind: 'started',
    link: {
      linkId: created.linkId,
      expiresAt: created.expiresAt,
      code,
      userId: keys.userId,
      deviceKey,
      linkSecret,
    },
  };
}

export type LinkPoll =
  | { kind: 'waiting' }
  /** `404`: the link expired, or the relay restarted. */
  | { kind: 'expired' }
  | { kind: 'ready'; linked: LinkedAgents }
  /** The value did not open, or broke a rule: nothing is pinned. */
  | { kind: 'invalid' }
  /** No answer now; ask again. */
  | { kind: 'error' };

/** One ask for the link. Step 3 on "ready": open the value and check every rule. */
export async function pollLink(link: PendingLink): Promise<LinkPoll> {
  let state: Awaited<ReturnType<typeof readDeviceLink>>;
  try {
    state = await readDeviceLink(link.linkId);
  } catch (error) {
    return isApiError(error) && error.status === 404 ? { kind: 'expired' } : { kind: 'error' };
  }
  if (state.status === 'waiting') return { kind: 'waiting' };
  try {
    const linked = await openLinkedAgents(state.sealed, {
      linkSecret: link.linkSecret,
      linkId: link.linkId,
      deviceKey: link.deviceKey,
    });
    return { kind: 'ready', linked };
  } catch {
    return { kind: 'invalid' };
  }
}

/** Step 5, and the cancel: the relay forgets the link. */
export function endLink(link: PendingLink): void {
  void deleteDeviceLink(link.linkId);
}

export type PinStatus =
  /** This account had no key pinned for the agent, or the user chose the new one. */
  | 'pinned'
  /** This account pinned the same key already. */
  | 'same'
  /** A different key is pinned and the user kept it. */
  | 'kept'
  | 'failed';

export interface PinOutcome {
  agentId: string;
  status: PinStatus;
  /** The order waits in the queue of the approving device. */
  queued: boolean;
}

export type PinResult =
  | { kind: 'done'; approverName: string; outcomes: PinOutcome[] }
  /** The account or its device key changed since the code was shown: nothing was pinned. */
  | { kind: 'failed' };

function sameBytes(a: Uint8Array, b: Uint8Array): boolean {
  return a.length === b.length && a.every((byte, index) => byte === b[index]);
}

/**
 * Step 4 and the marks of step 6. Only the pin of the signed-in account
 * counts; pins of other accounts on this device do not. No pin: the key is
 * pinned at once, because it came from an enrolled device inside a value that
 * opened with the link secret. The same key: nothing changes. A different
 * key: the user answers first, as for a pairing.
 */
export async function pinLinkedAgents(
  link: PendingLink,
  linked: LinkedAgents,
  confirmReplace: (agentId: string, savedFingerprint: string, newFingerprint: string) => Promise<boolean>,
): Promise<PinResult> {
  const keys = await accountDeviceKey();
  if (
    keys.kind === 'unavailable' ||
    keys.userId !== link.userId ||
    !sameBytes(keys.deviceKey.publicKey, link.deviceKey)
  ) {
    return { kind: 'failed' };
  }
  const { userId, deviceKey, store } = keys;
  const outcomes: PinOutcome[] = [];
  for (const agent of linked.agents) {
    const queued = agent.order === 'queued';
    const key = keyFromHex(agent.agentKey);
    if (key === null) {
      outcomes.push({ agentId: agent.agentId, status: 'failed', queued });
      continue;
    }
    let own: Bytes | null = null;
    try {
      own = (await store.pinsForAgent(agent.agentId)).find((pin) => pin.userId === userId)?.key ?? null;
    } catch {
      outcomes.push({ agentId: agent.agentId, status: 'failed', queued });
      continue;
    }
    let status: PinStatus;
    if (own !== null && sameBytes(own, key)) {
      status = 'same';
    } else {
      const go =
        own === null ||
        (await confirmReplace(agent.agentId, await keyFingerprint(own), await keyFingerprint(key)));
      if (!go) {
        status = 'kept';
      } else {
        const pinned = await pinEnrolledAgent(userId, agent.agentId, key, deviceKey, own !== null);
        status = pinned === 'pinned' ? 'pinned' : 'failed';
      }
    }
    if (status === 'pinned' || status === 'same') {
      if (queued) markApprovalPending(agent.agentId, linked.approvedBy.name);
      else if (status === 'same') forgetAgentFaults(agent.agentId);
    }
    outcomes.push({ agentId: agent.agentId, status, queued });
  }
  return { kind: 'done', approverName: linked.approvedBy.name, outcomes };
}
