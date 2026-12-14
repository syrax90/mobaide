import { describe, expect, it } from 'vitest';
import { sessionResponseSchema, type SessionResponse } from '../../protocol/dto/session';
import {
  groupSessionsByWorkspace,
  mergeWorkspaceOrder,
  OTHER_GROUP_KEY,
  reorderableWorkspaces,
  splitIdleWorkspaces,
  type SessionGroup,
} from './sessionsTree';

const session = (sessionId: string, over: Record<string, unknown> = {}): SessionResponse =>
  sessionResponseSchema.parse({
    session_id: sessionId,
    state: 'running',
    created_at: '2026-08-04T10:00:00Z',
    ...over,
  });

/** Each group as `[key, configured, session ids]`, in the order the panel shows them. */
const layout = (groups: readonly SessionGroup[]) =>
  groups.map((group) => [group.key, group.configured, group.sessions.map((s) => s.session_id)]);

describe('groupSessionsByWorkspace', () => {
  const workspaces = [
    { name: 'web', path: '/srv/web' },
    { name: 'docs', path: '/srv/docs' },
    { name: 'api', path: '/srv/api' },
  ];

  it("lists the agent's workspaces in its order, then names only sessions keep, then the rest", () => {
    const groups = groupSessionsByWorkspace(
      [
        session('s1', { project_name: 'web' }),
        session('s2', { project_name: 'zeta' }),
        session('s3', { cwd: '/tmp/scratch' }),
        session('s4', { project_name: 'api' }),
        session('s5', { project_name: 'alpha' }),
        session('s6', { project_name: 'web' }),
        session('s7'),
      ],
      workspaces,
    );

    // `docs` stays though empty: each listed workspace is where a new session
    // can start. `alpha` and `zeta` were deleted or renamed since, so nothing
    // can start there.
    expect(layout(groups)).toEqual([
      ['w:web', true, ['s1', 's6']],
      ['w:docs', true, []],
      ['w:api', true, ['s4']],
      ['w:alpha', false, ['s5']],
      ['w:zeta', false, ['s2']],
      [OTHER_GROUP_KEY, false, ['s3', 's7']],
    ]);
    expect(
      groupSessionsByWorkspace([session('s1', { project_name: 'web' })], workspaces).map(
        (group) => group.key,
      ),
    ).toEqual(['w:web', 'w:docs', 'w:api']);
  });

  it.each([
    ['names its workspace, whatever its folder', { project_name: 'app', cwd: '/srv/app/web' }, 'w:app'],
    [
      'runs in a worktree the workspace owns',
      { cwd: '/home/me/.mobaide/worktrees/app/cla-1', worktree_workspace: 'app' },
      'w:app',
    ],
    [
      'names its workspace and a worktree owner',
      { project_name: 'web', cwd: '/srv/app/web', worktree_workspace: 'app' },
      'w:web',
    ],
    ['ran inside a nested workspace', { cwd: '/srv/app/web/src' }, 'w:web'],
    ['ran in a workspace folder itself', { cwd: '/srv/app' }, 'w:app'],
    ['ran in a sibling that only shares a name prefix', { cwd: '/srv/app-old' }, OTHER_GROUP_KEY],
    ['ran in a Windows folder', { cwd: 'C:\\code\\tool\\bin' }, 'w:tool'],
    ['ran under a workspace at the filesystem root', { cwd: '/home/me' }, OTHER_GROUP_KEY],
    ['ran under a workspace at a drive root', { cwd: 'D:\\work' }, OTHER_GROUP_KEY],
  ])('groups a session that %s', (_case, over, key) => {
    // The shallower workspace comes first, so a first match would win wrongly;
    // a root workspace would otherwise claim every folder on the disk.
    const groups = groupSessionsByWorkspace(
      [session('s1', over)],
      [
        { name: 'root', path: '/' },
        { name: 'app', path: '/srv/app/' },
        { name: 'web', path: '/srv/app/web' },
        { name: 'tool', path: 'C:\\code\\tool' },
        { name: 'drive', path: 'D:\\' },
      ],
    );

    expect(groups.find((group) => group.sessions.length > 0)?.key).toBe(key);
  });
});

describe('splitIdleWorkspaces', () => {
  it('keeps the groups in use first and folds the empty workspaces away, each in its order', () => {
    const groups = groupSessionsByWorkspace(
      [
        session('s1', { project_name: 'api' }),
        session('s2', { project_name: 'legacy' }),
        session('s3', { cwd: '/tmp/scratch' }),
      ],
      [
        { name: 'web', path: '/srv/web' },
        { name: 'api', path: '/srv/api' },
        { name: 'docs', path: '/srv/docs' },
      ],
    );

    const { active, idle } = splitIdleWorkspaces(groups);

    expect(layout(active)).toEqual([
      ['w:api', true, ['s1']],
      ['w:legacy', false, ['s2']],
      [OTHER_GROUP_KEY, false, ['s3']],
    ]);
    expect(layout(idle)).toEqual([
      ['w:web', true, []],
      ['w:docs', true, []],
    ]);
    // Only configured workspaces can be saved in a new order.
    expect(reorderableWorkspaces(active)).toEqual(['api']);
  });
});

describe('mergeWorkspaceOrder', () => {
  it('puts the moved workspaces into the places they held and leaves the rest where they were', () => {
    // b, c and d hold sessions; a and e are under "Other workspaces".
    expect(mergeWorkspaceOrder(['a', 'b', 'c', 'd', 'e'], ['d', 'b', 'c'])).toEqual([
      'a',
      'd',
      'b',
      'c',
      'e',
    ]);
  });

  it('ignores a moved name the agent no longer has, so the list it sends stays complete', () => {
    // `gone` was deleted on another device while the user dragged.
    expect(mergeWorkspaceOrder(['a', 'b', 'c'], ['c', 'gone', 'a'])).toEqual(['c', 'b', 'a']);
    expect(mergeWorkspaceOrder(['a', 'b'], [])).toEqual(['a', 'b']);
  });
});
