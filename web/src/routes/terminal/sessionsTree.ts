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
 * names it; one started in a typed folder belongs to the deepest workspace
 * whose folder holds it, so a path typed by hand still lands with its project.
 */
function workspaceOf(
  session: SessionResponse,
  workspaces: readonly GroupWorkspace[],
): string | null {
  if (session.project_name !== undefined && session.project_name !== '') {
    return session.project_name;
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
