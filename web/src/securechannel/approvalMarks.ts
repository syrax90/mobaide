import { isValidAgentId, isValidUserId } from '../protocol/ids';
import type { ApprovalMarksStore } from './runtime';
import { isValidDeviceName } from './secureChannel';

const APPROVAL_MARKS_KEY = 'mobaide-secure-channel-approvals';

type Entries = [string, [string, string][]][];

function readMarks(storage: Pick<Storage, 'getItem'>): Entries {
  try {
    const stored: unknown = JSON.parse(storage.getItem(APPROVAL_MARKS_KEY) ?? '[]');
    if (!Array.isArray(stored)) return [];
    const entries: Entries = [];
    for (const entry of stored as unknown[]) {
      if (!Array.isArray(entry)) continue;
      const [userId, marks] = entry as unknown[];
      if (!isValidUserId(userId) || !Array.isArray(marks)) continue;
      const kept: [string, string][] = [];
      for (const mark of marks as unknown[]) {
        if (!Array.isArray(mark)) continue;
        const [agentId, name] = mark as unknown[];
        if (isValidAgentId(agentId) && typeof name === 'string' && isValidDeviceName(name)) {
          kept.push([agentId, name]);
        }
      }
      entries.push([userId, kept]);
    }
    return entries;
  } catch {
    return [];
  }
}

/**
 * The approvals on the way (PROTOCOL.md "Secure channel device approval", new
 * device step 6): for each account, the agents that an approval gave with the
 * order `queued`, and the name of the approving device. `localStorage`, next
 * to the other per-account facts: it holds IDs and names only, no key.
 */
export function approvalMarksStore(
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>,
): ApprovalMarksStore {
  return {
    read(userId) {
      return readMarks(storage).find(([owner]) => owner === userId)?.[1] ?? [];
    },
    write(userId, marks) {
      try {
        const others = readMarks(storage).filter(([owner]) => owner !== userId);
        const entries: Entries = marks.length === 0 ? others : [...others, [userId, marks]];
        if (entries.length === 0) storage.removeItem(APPROVAL_MARKS_KEY);
        else storage.setItem(APPROVAL_MARKS_KEY, JSON.stringify(entries));
      } catch {
        // Storage denied: the marks live in memory for this page.
      }
    },
  };
}
