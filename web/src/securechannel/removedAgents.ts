import { isValidAgentId, isValidUserId } from '../protocol/ids';
import type { RemovedAgentsStore } from './runtime';

const REMOVED_AGENTS_KEY = 'mobaide-secure-channel-removed';

/** Pairs of an account and its agent IDs: a list, so no ID is ever an object key. */
function readRemoved(storage: Pick<Storage, 'getItem'>): [string, string[]][] {
  try {
    const stored: unknown = JSON.parse(storage.getItem(REMOVED_AGENTS_KEY) ?? '[]');
    if (!Array.isArray(stored)) return [];
    const entries: [string, string[]][] = [];
    for (const entry of stored as unknown[]) {
      if (!Array.isArray(entry)) continue;
      const [userId, agentIds] = entry as unknown[];
      if (!isValidUserId(userId) || !Array.isArray(agentIds)) continue;
      entries.push([userId, (agentIds as unknown[]).filter(isValidAgentId)]);
    }
    return entries;
  } catch {
    return [];
  }
}

/**
 * Where "this device was removed from this computer" waits for the next page
 * load. `localStorage`: it holds agent IDs only, and every tab must see it.
 */
export function removedAgentsStore(
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>,
): RemovedAgentsStore {
  return {
    read(userId) {
      return readRemoved(storage).find(([owner]) => owner === userId)?.[1] ?? [];
    },
    write(userId, agentIds) {
      try {
        const others = readRemoved(storage).filter(([owner]) => owner !== userId);
        const entries = agentIds.length === 0 ? others : [...others, [userId, agentIds]];
        if (entries.length === 0) storage.removeItem(REMOVED_AGENTS_KEY);
        else storage.setItem(REMOVED_AGENTS_KEY, JSON.stringify(entries));
      } catch {
        // Storage denied: the state lives in memory for this page.
      }
    },
  };
}
