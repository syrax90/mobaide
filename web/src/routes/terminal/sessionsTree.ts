/**
 * The sessions panel's tree under one agent: its sessions grouped by
 * workspace. Pure, so the grouping rules are testable without a DOM.
 */
import type { WorkspaceSummary } from '../../api/workspaceRepository';
import type { SessionResponse } from '../../protocol/dto/session';

export interface SessionGroup {
  /** Unique within one agent; rows and the collapsed state are keyed by it. */
  key: string;
  /** The workspace name, or `null` for the sessions that belong to none. */
  workspace: string | null;
  /** The agent still has this workspace, so a session can be started in it. */
  configured: boolean;
  sessions: SessionResponse[];
}

type GroupWorkspace = Pick<WorkspaceSummary, 'name' | 'path'>;

/** The key of the group for sessions outside every workspace. */
export const OTHER_GROUP_KEY = 'other';

function holdsFolder(workspacePath: string, cwd: string): boolean {
  const base = workspacePath.replace(/[\\/]+$/, '');
  // A workspace at a filesystem root would claim every folder on the disk.
  if (base === '' || /^[A-Za-z]:$/.test(base)) return false;
  return cwd === base || cwd.startsWith(`${base}/`) || cwd.startsWith(`${base}\\`);
}

/**
 * Which workspace a session belongs to. A session started from a workspace
 * names it, and an Auto Scan session names the workspace that owns its
 * worktree; one started in a typed folder belongs to the deepest workspace
 * whose folder holds it, so a path typed by hand still lands with its project.
 */
function workspaceOf(
  session: SessionResponse,
  workspaces: readonly GroupWorkspace[],
): string | null {
  if (session.project_name !== undefined && session.project_name !== '') {
    return session.project_name;
  }
  if (session.worktree_workspace !== undefined && session.worktree_workspace !== '') {
    return session.worktree_workspace;
  }
  const cwd = session.cwd;
  if (cwd === undefined || cwd === '') return null;
  let owner: GroupWorkspace | null = null;
  for (const workspace of workspaces) {
    if (!holdsFolder(workspace.path, cwd)) continue;
    if (owner === null || workspace.path.length > owner.path.length) owner = workspace;
  }
  return owner?.name ?? null;
}

/**
 * Every workspace of the agent in its own order, each with its sessions (empty
 * ones too, so each can start a session), then the workspaces that only
 * sessions still name (deleted or renamed since), then the sessions outside
 * every workspace. Sessions keep the agent's order inside a group.
 */
export function groupSessionsByWorkspace(
  sessions: readonly SessionResponse[],
  workspaces: readonly GroupWorkspace[],
): SessionGroup[] {
  const configured = new Set(workspaces.map((workspace) => workspace.name));
  const byWorkspace = new Map<string, SessionResponse[]>();
  const other: SessionResponse[] = [];
  for (const session of sessions) {
    const name = workspaceOf(session, workspaces);
    if (name === null) {
      other.push(session);
      continue;
    }
    const list = byWorkspace.get(name);
    if (list === undefined) byWorkspace.set(name, [session]);
    else list.push(session);
  }

  const groups: SessionGroup[] = workspaces.map((workspace) => ({
    key: `w:${workspace.name}`,
    workspace: workspace.name,
    configured: true,
    sessions: byWorkspace.get(workspace.name) ?? [],
  }));
  const unlisted = [...byWorkspace.keys()]
    .filter((name) => !configured.has(name))
    .sort((a, b) => a.localeCompare(b));
  for (const name of unlisted) {
    groups.push({
      key: `w:${name}`,
      workspace: name,
      configured: false,
      sessions: byWorkspace.get(name) ?? [],
    });
  }
  if (other.length > 0) {
    groups.push({ key: OTHER_GROUP_KEY, workspace: null, configured: false, sessions: other });
  }
  return groups;
}

/**
 * The key of the "Other workspaces" node, which holds the workspaces with no
 * session. Folded by default, so its fold key in the panel store means the
 * user opened it. Workspace keys start with `w:`, so it cannot clash.
 */
export const IDLE_GROUP_KEY = 'idle';

export interface WorkspaceSections {
  /** The groups with at least one row, in the tree's order. */
  active: SessionGroup[];
  /** The agent's workspaces with no session, in its order. */
  idle: SessionGroup[];
}

/**
 * The tree's two parts under one agent: the workspaces where the user works
 * now first, and the rest folded away under "Other workspaces", so a long
 * list of unused workspaces does not push the sessions off screen. A row that
 * is still fading out keeps its group in the first part until it is gone.
 */
export function splitIdleWorkspaces(groups: readonly SessionGroup[]): WorkspaceSections {
  const active: SessionGroup[] = [];
  const idle: SessionGroup[] = [];
  for (const group of groups) {
    (group.sessions.length > 0 ? active : idle).push(group);
  }
  return { active, idle };
}

/** The workspace names of the groups the user can drag into a new order. */
export function reorderableWorkspaces(groups: readonly SessionGroup[]): string[] {
  return groups.flatMap((group) =>
    group.configured && group.workspace !== null ? [group.workspace] : [],
  );
}

/**
 * The agent's whole workspace order after the user dragged some of them:
 * the names in `moved` take the places those names held in `all`, in their
 * new order, and every other workspace keeps its place. `PATCH
 * /api/projects/order` takes only the complete list.
 */
export function mergeWorkspaceOrder(all: readonly string[], moved: readonly string[]): string[] {
  const known = new Set(all);
  const placed = moved.filter((name) => known.has(name));
  const movedSet = new Set(placed);
  let next = 0;
  return all.map((name) => {
    if (!movedSet.has(name)) return name;
    const replacement = placed[next] ?? name;
    next += 1;
    return replacement;
  });
}

/** The sessions in the order the panel shows them, for "the nearest row". */
export function displayOrder(groups: readonly SessionGroup[]): SessionResponse[] {
  return groups.flatMap((group) => group.sessions);
}

/** The last segment of a folder path, for a row its group does not name. */
export function folderName(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, '');
  const cut = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'));
  return trimmed.slice(cut + 1) || path;
}
