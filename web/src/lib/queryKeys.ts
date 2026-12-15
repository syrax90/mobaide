/**
 * The one place query keys are spelled.
 *
 * Before WEB-04 each key was a module-local tuple next to its only consumer,
 * which worked because nothing else needed to name them. The WS event bridge
 * changes that: it invalidates lists it does not own, from outside React, so a
 * typo would fail silently as a no-op invalidation.
 *
 * Keys are account-agnostic by design — `src/auth/install.ts` drops the whole
 * cache when the signed-in user changes, rather than scoping every key.
 * Agent-scoped keys are prefixed so `['agent', id]` invalidates everything
 * belonging to one agent.
 */

/** What identifies one diff request; the object form keeps the key readable. */
export interface SessionGitDiffKey {
  path: string;
  scope: string;
  context: number;
  origPath?: string;
}

export const queryKeys = {
  serverInfo: () => ['server-info'] as const,
  devices: () => ['devices'] as const,
  agents: () => ['agents'] as const,
  templates: () => ['templates'] as const,
  customAgentTypes: () => ['custom-agent-types'] as const,
  /** The account's order of the create-session mode picker's cards. */
  sessionModeOrder: () => ['session-mode-order'] as const,
  /**
   * Cloud voice input for the account: whether it is offered and works, the
   * limits, today's use, and the per-agent engine choices.
   */
  cloudVoice: () => ['cloud-voice'] as const,
  /**
   * One in-flight device-code pairing request.
   *
   * Polled rather than pushed: pairing is a short foreground handshake with no
   * entity behind it to carry a `*.changed` event, and the poll stops as soon
   * as the request settles.
   */
  devicePairing: (requestId: string) => ['device-pairing', requestId] as const,
  /** The relay's signing fingerprint and this account's recorded pin. */
  trustPin: () => ['trust-pin'] as const,

  agent: (agentId: string) => ['agent', agentId] as const,
  sessions: (agentId: string) => ['agent', agentId, 'sessions'] as const,
  workspaces: (agentId: string) => ['agent', agentId, 'workspaces'] as const,
  /**
   * One workspace's branches and worktrees. The prefix `['agent', id, 'git']`
   * invalidates every workspace's list at once, which is what a reconnect needs:
   * `git.changed` only fires on a change, so a socket that was down leaves each
   * cached list unverifiable.
   */
  gitItems: (agentId: string, workspaceName: string) =>
    ['agent', agentId, 'git', workspaceName] as const,
  gitItemsRoot: (agentId: string) => ['agent', agentId, 'git'] as const,
  /**
   * The New Session base-branch list. Nested under `gitItems` on purpose: the
   * same `git.changed` and reconnect invalidations keep it current.
   */
  worktreeBases: (agentId: string, workspaceName: string) =>
    ['agent', agentId, 'git', workspaceName, 'worktree-bases'] as const,
  /**
   * Linear labels and states for one workspace's Auto Scan filter.
   *
   * Deliberately **not** nested under `workspaces`: query keys match by prefix, so
   * a key like `['agent', id, 'workspaces', name, 'linear']` would make every
   * workspace-list invalidation re-hit the rate-limited Linear API.
   */
  linearMetadata: (agentId: string, workspaceName: string) =>
    ['agent', agentId, 'linear', workspaceName] as const,
  /**
   * The in-session git Changes viewer: one session's working-tree status and
   * its per-file diffs.
   *
   * Its own segment, not `gitItems`' `['agent', id, 'git', …]`: a session id in
   * the slot a workspace name occupies would prefix-collide, and the workspace
   * lists' reconnect sweep and `git.changed` invalidations would refetch every
   * open viewer's poll.
   */
  sessionGitRoot: (agentId: string) => ['agent', agentId, 'session-git'] as const,
  sessionGit: (agentId: string, sessionId: string) =>
    ['agent', agentId, 'session-git', sessionId] as const,
  sessionGitStatus: (agentId: string, sessionId: string) =>
    ['agent', agentId, 'session-git', sessionId, 'status'] as const,
  /** Every diff of one session — the prefix a moved working tree invalidates. */
  sessionGitDiffs: (agentId: string, sessionId: string) =>
    ['agent', agentId, 'session-git', sessionId, 'diff'] as const,
  sessionGitDiff: (agentId: string, sessionId: string, request: SessionGitDiffKey) =>
    ['agent', agentId, 'session-git', sessionId, 'diff', request] as const,
  /** The commit sheet's author identity and previous commit; under the same prefix so a commit's `git.changed` echo re-reads it. */
  sessionGitCommitContext: (agentId: string, sessionId: string) =>
    ['agent', agentId, 'session-git', sessionId, 'commit-context'] as const,
  /**
   * One fetch / pull / push job's snapshot: written by the socket frames,
   * polled while it runs. Under the session prefix on purpose — the `git.changed`
   * that follows every job and the reconnect sweep both re-read a running one,
   * and a finished one is disabled, so neither can turn its expiry into a 404.
   */
  sessionGitJob: (agentId: string, sessionId: string, jobId: string) =>
    ['agent', agentId, 'session-git', sessionId, 'job', jobId] as const,
  /** The newest job of one session, as the socket frames report it — never fetched. */
  sessionGitLatestJob: (agentId: string, sessionId: string) =>
    ['agent', agentId, 'session-git', sessionId, 'latest-job'] as const,
  /**
   * One conflicted file as the resolver read it. Deliberately outside the
   * `session-git` prefix: the text seeds an editor draft, so neither a
   * `git.changed` echo nor the reconnect sweep may re-read it behind the
   * user's back — only an explicit reload does.
   */
  sessionGitConflict: (agentId: string, sessionId: string, path: string) =>
    ['agent', agentId, 'session-git-conflict', sessionId, path] as const,
  autoscan: (agentId: string) => ['agent', agentId, 'autoscan'] as const,
  /**
   * The Auto Scan wizard's GitHub readiness and label list for one workspace.
   *
   * Its own segment, not under `autoscan`: query keys match by prefix, and every
   * Auto Scan list invalidation (each agent-channel connect) would otherwise
   * re-run `gh` on the PC.
   */
  githubStatus: (agentId: string, workspaceName: string) =>
    ['agent', agentId, 'autoscan-github', workspaceName, 'status'] as const,
  githubLabels: (agentId: string, workspaceName: string) =>
    ['agent', agentId, 'autoscan-github', workspaceName, 'labels'] as const,
  /** The Auto Scan templates saved on the PC; its own segment for the same reason. */
  autoscanTemplates: (agentId: string) => ['agent', agentId, 'autoscan-templates'] as const,
  /** Which CLIs the agent has installed, and the models each advertises. */
  agentCapabilities: (agentId: string) => ['agent', agentId, 'capabilities'] as const,
  /**
   * The agent's voice input status. Written by `voice.changed` (a full
   * snapshot, republished on every events-channel connect) and by the
   * install / cancel / remove answers.
   */
  voiceStatus: (agentId: string) => ['agent', agentId, 'voice'] as const,
  /**
   * The agent's own settings (keep awake). Written by `agent_settings.changed`
   * (a full snapshot, republished on every events-channel connect) and by the
   * write answers.
   */
  agentSettings: (agentId: string) => ['agent', agentId, 'settings'] as const,
  /**
   * The devices that one agent lets connect (`GET /api/secure/devices`, request
   * channel only). `secure_devices.changed` is a pointer to it: invalidated.
   */
  secureDevices: (agentId: string) => ['agent', agentId, 'secure-devices'] as const,
  /**
   * `capabilities.fs.dirs` for the path fields. Its own key rather than an
   * observer of `agentCapabilities`, whose wizard observer deliberately keeps
   * `gcTime: 0` — a second observer would stretch that entry's lifetime.
   */
  agentFsDirs: (agentId: string) => ['agent', agentId, 'capabilities', 'fs-dirs'] as const,
  /**
   * Whether the agent has `capabilities.autoscan`, for the workspace form. Its
   * own key for the reason `agentFsDirs` gives.
   */
  agentAutoScanSupport: (agentId: string) =>
    ['agent', agentId, 'capabilities', 'autoscan'] as const,
  /**
   * The custom agent types that one computer keeps (agents with
   * `capabilities.custom_agent_types.local`). Written by
   * `custom_agent_types.changed`, a full snapshot that is also in the snapshot
   * of each new events connection.
   */
  agentCustomAgentTypes: (agentId: string) => ['agent', agentId, 'custom-agent-types'] as const,
  /**
   * Whether the agent keeps its own custom agent types, for the screens that
   * only name a custom kind. Its own key for the reason `agentFsDirs` gives.
   */
  agentCustomTypesSupport: (agentId: string) =>
    ['agent', agentId, 'capabilities', 'custom-agent-types'] as const,
  /**
   * The dev-server previews of one agent, with the port hints of one session
   * (`null`: none). `previews.changed` writes the grants and the state into
   * every entry of the agent; the hints come from the GET alone.
   */
  previews: (agentId: string, sessionId: string | null) =>
    ['agent', agentId, 'previews', sessionId] as const,
  /** Every `previews` entry of one agent, for the event that patches them all. */
  previewsOfAgent: (agentId: string) => ['agent', agentId, 'previews'] as const,
  /** "Continue a session": one chat agent's stored sessions, in one folder or all (`null`). */
  chatStoredSessions: (agentId: string, kind: string, cwd: string | null) =>
    ['agent', agentId, 'chat-stored', kind, cwd] as const,
};

/**
 * Options for a list the server pushes over WebSocket.
 *
 * Such a list is only ever stale because an event said so, so time-based
 * staleness is pure noise. This is opt-in rather than a global default: the
 * queries that exist today (`server-info`, `devices`) have no push channel, and
 * an `Infinity` default would freeze them.
 */
export const wsBackedQueryOptions = {
  staleTime: Infinity,
} as const;
