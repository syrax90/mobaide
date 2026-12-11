import { describe, expect, it } from 'vitest';
import { sessionResponseSchema, type SessionResponse } from '../../protocol/dto/session';
import { groupSessionsByWorkspace, OTHER_GROUP_KEY, type SessionGroup } from './sessionsTree';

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
