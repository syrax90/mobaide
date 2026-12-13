/**
 * Turns the secure channel on for the app. Called once from `main.tsx`.
 *
 * It binds the key store to the signed-in account and gives the agent API
 * client its transport. Until this runs the key state of the device is
 * unknown, and outside a unit test nothing reaches an agent.
 */
import { setAgentTransport } from '../api/clients';
import { useSessionStore } from '../auth/sessionStore';
import { APPROVAL_REFUSALS_KEY, approvalMarksStore } from './approvalMarks';
import { SecureChannelKeyStore } from './keyStore';
import { orderQueueStore } from './orderQueue';
import { installOrderQueue } from './orders';
import { BROWSERS_REFUSED_AGENTS_KEY, removedAgentsStore } from './removedAgents';
import { resetRequestChannels, secureAgentTransport, watchRequestChannels } from './requestTransport';
import { watchStrictRefusals } from './strictMode';
import {
  activateAccount,
  installSecureChannelRuntime,
  type ApprovalMarksStore,
  type BroadcastLike,
  type DeletionMarkers,
  type RemovedAgentsStore,
} from './runtime';

const BROADCAST_NAME = 'mobaide-secure-channel';
const DELETE_PENDING_KEY = 'mobaide-secure-channel-delete-pending';

/**
 * The accounts whose keys the user deleted and whose deletion is not checked
 * yet. `localStorage`, not the key store: the marker must survive a key store
 * that refused the deletion.
 */
const deletionMarkers: DeletionMarkers = {
  read() {
    try {
      const stored: unknown = JSON.parse(localStorage.getItem(DELETE_PENDING_KEY) ?? '[]');
      return Array.isArray(stored)
        ? stored.filter((userId): userId is string => typeof userId === 'string')
        : [];
    } catch {
      return [];
    }
  },
  write(userIds) {
    try {
      if (userIds.length === 0) localStorage.removeItem(DELETE_PENDING_KEY);
      else localStorage.setItem(DELETE_PENDING_KEY, JSON.stringify(userIds));
    } catch {
      // Storage denied: the runtime keeps the marker in memory for this page.
    }
  },
};

function openRemovedAgents(key?: string): RemovedAgentsStore | null {
  try {
    return removedAgentsStore(localStorage, key);
  } catch {
    return null;
  }
}

function openApprovalMarks(key?: string): ApprovalMarksStore | null {
  try {
    return approvalMarksStore(localStorage, key);
  } catch {
    return null;
  }
}

function openLocalStorage(): Storage | null {
  try {
    return localStorage;
  } catch {
    return null;
  }
}

/** A pinned key must outlive the browser's storage clean-up, where the browser allows it. */
function persistStorage(): void {
  try {
    void navigator.storage.persist().catch(() => undefined);
  } catch {
    // No Storage API in this browser.
  }
}

let probe: Promise<boolean> | null = null;

/** Whether this browser has X25519 in Web Crypto (Chrome or Edge 133, Firefox 130, Safari 17). */
export function x25519Supported(): Promise<boolean> {
  probe ??= (async () => {
    try {
      await crypto.subtle.generateKey({ name: 'X25519' }, false, ['deriveBits']);
      return true;
    } catch {
      return false;
    }
  })();
  return probe;
}

function openKeyStore(): SecureChannelKeyStore | null {
  try {
    return new SecureChannelKeyStore();
  } catch {
    return null;
  }
}

function openBroadcast(): BroadcastLike | null {
  try {
    return new BroadcastChannel(BROADCAST_NAME) as unknown as BroadcastLike;
  } catch {
    return null;
  }
}

export function installSecureChannel(): void {
  const orderQueue = orderQueueStore(openLocalStorage());
  installOrderQueue(orderQueue);
  installSecureChannelRuntime({
    keyStore: openKeyStore(),
    userId: () => useSessionStore.getState().session?.userId ?? null,
    x25519Supported,
    broadcast: openBroadcast(),
    deletionMarkers,
    persistStorage,
    removedAgents: openRemovedAgents(),
    browsersRefusedAgents: openRemovedAgents(BROWSERS_REFUSED_AGENTS_KEY),
    approvalMarks: openApprovalMarks(),
    approvalRefusals: openApprovalMarks(APPROVAL_REFUSALS_KEY),
    orderQueue,
  });
  setAgentTransport(secureAgentTransport);
  watchRequestChannels();
  watchStrictRefusals();

  const sync = (): void => {
    const userId = useSessionStore.getState().session?.userId ?? null;
    if (userId === null) resetRequestChannels();
    activateAccount(userId);
  };
  sync();
  useSessionStore.subscribe(sync);
}
