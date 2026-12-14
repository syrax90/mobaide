/**
 * Optimistic reorder, reconciled against the echoed snapshot.
 *
 * `PATCH /api/projects/order` takes the **whole** name list and 400s on any
 * duplicate, missing or unknown name, so a reorder is never a delta. The
 * optimistic order is held as an *override* rather than written over the cache:
 * the cache stays whatever the server last said, and the override decides how it
 * is displayed until the server agrees. That is the Android `combine` / iOS
 * `recompute` algorithm, and it is what keeps a two-client test flicker-free —
 * the echo arrives with the new order, matches, and the override simply drops.
 */
import type { WorkspaceInfo } from '../../api/workspaceRepository';

/** The toast after a reorder save failed and the list went back. */
export const REORDER_FAILED = 'Reorder failed — reverted.';

export function moveItem<T>(items: readonly T[], from: number, to: number): T[] {
  const next = [...items];
  if (from < 0 || from >= next.length || to < 0 || to >= next.length || from === to) {
    return next;
  }
  const [moved] = next.splice(from, 1);
  // `noUncheckedIndexedAccess` makes the splice result `T | undefined`, and the
  // bounds check above is not visible to the compiler.
  if (moved === undefined) return next;
  next.splice(to, 0, moved);
  return next;
}

/** Server order — the list as it arrives, already sorted by the repository. */
function serverNames(workspaces: readonly WorkspaceInfo[]): string[] {
  return workspaces.map((workspace) => workspace.name);
}

export interface ReconciledOrder {
  workspaces: WorkspaceInfo[];
  /** The override to keep holding, or `null` once the server has caught up. */
  pendingOrder: string[] | null;
}

/**
 * Apply a pending order to a fresh snapshot.
 *
 * The override is released only when the snapshot's own order **exactly** equals
 * it. Releasing on anything less — say, on the first snapshot to arrive after
 * the PATCH — would let an unrelated `projects.changed` (someone renaming a
 * workspace from their phone) drop the override mid-flight and snap the list back.
 *
 * A name the override does not mention sorts last, which is what a workspace
 * created by another client does while a reorder is in flight.
 */
export function reconcileOrder(
  workspaces: readonly WorkspaceInfo[],
  pendingOrder: readonly string[] | null,
): ReconciledOrder {
  if (pendingOrder === null) {
    return { workspaces: [...workspaces], pendingOrder: null };
  }
  const names = serverNames(workspaces);
  if (names.length === pendingOrder.length && names.every((n, i) => n === pendingOrder[i])) {
    return { workspaces: [...workspaces], pendingOrder: null };
  }
  const rank = new Map(pendingOrder.map((name, index) => [name, index]));
  const ordered = [...workspaces].sort(
    (a, b) =>
      (rank.get(a.name) ?? Number.MAX_SAFE_INTEGER) -
      (rank.get(b.name) ?? Number.MAX_SAFE_INTEGER),
  );
  return { workspaces: ordered, pendingOrder: [...pendingOrder] };
}

/** What the live region says after a keyboard or button move. */
export function moveAnnouncement(name: string, index: number, total: number): string {
  return `${name} moved to position ${String(index + 1)} of ${String(total)}`;
}
