import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubLocalStorage } from '../test/localStorageStub';

// Before importing the store, so zustand's
// `createJSONStorage(() => window.localStorage)` captures the stand-in.
stubLocalStorage();

const { readLaunchPrefs, useLaunchPrefsStore } = await import('./launchPrefsStore');

const STORAGE_KEY = 'mobaide-launch-prefs';

const CLAUDE_BLOB = {
  model: 'sonnet',
  effort: 'max',
  fastMode: true,
  ultracode: true,
  appendSystemPrompt: 'be terse',
  skipPermissions: true,
  noMemory: true,
  planMode: true,
  debug: true,
  focusMode: true,
  terminalUi: true,
};

/** What a stored Claude blob reads back as: the blob plus the defaults of the keys it never carried. */
const CLAUDE_PREFS = { ...CLAUDE_BLOB, codeMode: false };

const CODEX_BLOB = {
  model: 'gpt-5.4',
  sandbox: 'read-only',
  approval: 'never',
  fullAuto: true,
  autoReview: false,
  reasoningEffort: 'minimal',
  terminalUi: true,
} as const;

const ANTIGRAVITY_BLOB = {
  model: 'Gemini 3.1 Pro (High)',
  skipPermissions: true,
  sandbox: false,
  terminalUi: true,
};

const COPILOT_BLOB = {
  allowAll: true,
  sandbox: true,
  fusionTier: 'high',
  terminalUi: true,
} as const;

const CURSOR_BLOB = { force: true, terminalUi: true };

const JUNIE_BLOB = { planMode: true, brave: true, terminalUi: true };

const PI_BLOB = { terminalUi: true };

const PI_PREFS = { terminalUi: true, codeMode: false };

const CLAUDE_DEFAULTS = {
  model: null,
  effort: 'high',
  fastMode: false,
  ultracode: false,
  appendSystemPrompt: '',
  skipPermissions: false,
  noMemory: false,
  planMode: false,
  debug: false,
  focusMode: true,
  terminalUi: false,
  codeMode: false,
} as const;

async function rehydrateWith(state: Record<string, unknown>) {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ state, version: 0 }));
  await useLaunchPrefsStore.persist.rehydrate();
  return readLaunchPrefs();
}

beforeEach(() => {
  // setState writes back through the persist middleware, so reset the
  // in-memory singleton first and clear storage after.
  useLaunchPrefsStore.setState({
    claude: null,
    autoScan: null,
    codex: null,
    antigravity: null,
    opencode: null,
    copilot: null,
    cursor: null,
    junie: null,
    pi: null,
    richAnswers: {},
    lastWorkspaceName: null,
  });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('hydration', () => {
  it('restores every stored bucket and leaves the untouched ones unlaunched', async () => {
    const prefs = await rehydrateWith({
      claude: CLAUDE_BLOB,
      codex: CODEX_BLOB,
      antigravity: ANTIGRAVITY_BLOB,
      lastProjectName: 'mobaide',
    });

    expect(prefs.claude).toEqual(CLAUDE_PREFS);
    expect(prefs.codex).toEqual(CODEX_BLOB);
    expect(prefs.antigravity).toEqual(ANTIGRAVITY_BLOB);
    expect(prefs.lastWorkspaceName).toBe('mobaide');
    // `null`, not defaults: that is what keeps Auto Scan's skip-permissions
    // default of `true` alive for a profile that has never run a scan.
    expect(prefs.autoScan).toBeNull();
  });

  it('takes the mobile data-class default for a key the blob never carried', async () => {
    const prefs = await rehydrateWith({ claude: { model: 'haiku' }, codex: {}, antigravity: {} });

    expect(prefs.claude).toEqual({ ...CLAUDE_DEFAULTS, model: 'haiku' });
    expect(prefs.codex).toEqual({
      model: null,
      sandbox: 'workspace-write',
      approval: 'on-request',
      fullAuto: false,
      autoReview: false,
      reasoningEffort: 'high',
      terminalUi: false,
    });
    expect(prefs.antigravity).toEqual({
      model: null,
      skipPermissions: false,
      sandbox: false,
      terminalUi: false,
    });
  });

  it('restores Codex Terminal UI off for a blob saved before the toggle existed', async () => {
    const legacy: Record<string, unknown> = { ...CODEX_BLOB };
    delete legacy.terminalUi;

    const prefs = await rehydrateWith({ codex: legacy });

    expect(prefs.codex).toEqual({ ...CODEX_BLOB, terminalUi: false });
  });

  it('restores a Codex blob saved with the retired untrusted approval as on-request', async () => {
    const prefs = await rehydrateWith({ codex: { ...CODEX_BLOB, approval: 'untrusted' } });

    expect(prefs.codex).toEqual({ ...CODEX_BLOB, approval: 'on-request' });
  });

  it('voids the Codex bucket for a wrong-typed terminalUi', async () => {
    expect((await rehydrateWith({ codex: { ...CODEX_BLOB, terminalUi: 'on' } })).codex).toBeNull();
  });

  it('restores the OpenCode bucket, with the defaults for keys the blob never carried', async () => {
    expect((await rehydrateWith({ opencode: { autoApprove: true, terminalUi: true } })).opencode)
      .toEqual({ autoApprove: true, terminalUi: true, codeMode: true });
    expect((await rehydrateWith({ opencode: {} })).opencode).toEqual({
      autoApprove: false,
      terminalUi: false,
      codeMode: true,
    });
  });

  it.each([
    ['a wrong-typed autoApprove', { autoApprove: 'yes', terminalUi: false }],
    ['a wrong-typed terminalUi', { autoApprove: true, terminalUi: 1 }],
    ['a bucket that is not an object', 'opencode'],
  ])('voids the OpenCode bucket for %s', async (_name, blob) => {
    // A tampered or damaged blob must not turn auto-approve on by coercion.
    expect((await rehydrateWith({ opencode: blob })).opencode).toBeNull();
  });

  it('restores focus view on for a blob saved before the toggle existed', async () => {
    // CLAUDE_BLOB predates focusMode; a stored `false` must still win over the default.
    const prefs = await rehydrateWith({
      claude: CLAUDE_BLOB,
      autoScan: { ...CLAUDE_BLOB, focusMode: false },
    });

    expect(prefs.claude?.focusMode).toBe(true);
    expect(prefs.autoScan?.focusMode).toBe(false);
  });

  it('voids the bucket for a wrong-typed focusMode', async () => {
    expect((await rehydrateWith({ claude: { ...CLAUDE_BLOB, focusMode: 'on' } })).claude).toBeNull();
  });

  it('voids the whole bucket for a present but wrong-typed field', async () => {
    // A typed `@Serializable`/`Codable` decode fails outright rather than
    // salvaging the readable fields, and a hand-edited value must not reach the
    // wizard. Neighbouring buckets are unaffected.
    const prefs = await rehydrateWith({
      claude: { ...CLAUDE_BLOB, fastMode: 'yes' },
      autoScan: CLAUDE_BLOB,
      antigravity: { ...ANTIGRAVITY_BLOB, model: 7 },
    });

    expect(prefs.claude).toBeNull();
    expect(prefs.antigravity).toBeNull();
    expect(prefs.autoScan).toEqual(CLAUDE_PREFS);
  });

  it('voids the bucket for an enum value outside the wire vocabulary', async () => {
    const bad = async (state: Record<string, unknown>) => (await rehydrateWith(state)).codex;

    expect(
      (await rehydrateWith({ claude: { ...CLAUDE_BLOB, effort: 'insane' } })).claude,
    ).toBeNull();
    expect(await bad({ codex: { ...CODEX_BLOB, sandbox: 'yolo' } })).toBeNull();
    expect(await bad({ codex: { ...CODEX_BLOB, approval: 'maybe' } })).toBeNull();
    // `reasoningEffort` is deliberately NOT vocabulary-checked: the effort set
    // is agent-enumerated per model, so a persisted catalog effort like
    // `ultra` must restore rather than void the bucket. A non-string still voids.
    expect(await bad({ codex: { ...CODEX_BLOB, reasoningEffort: 'ultra' } })).toEqual({
      ...CODEX_BLOB,
      reasoningEffort: 'ultra',
    });
    expect(await bad({ codex: { ...CODEX_BLOB, reasoningEffort: 7 } })).toBeNull();
    // `null` is a real third state on web ("Agent default"), not a bad value.
    expect(await bad({ codex: { ...CODEX_BLOB, reasoningEffort: null } })).toEqual({
      ...CODEX_BLOB,
      reasoningEffort: null,
    });
  });

  it('restores the Copilot bucket, defaults a missing key and voids a wrong-typed one', async () => {
    expect((await rehydrateWith({ copilot: COPILOT_BLOB })).copilot).toEqual(COPILOT_BLOB);
    expect((await rehydrateWith({ copilot: { allowAll: true } })).copilot).toEqual({
      allowAll: true,
      sandbox: false,
      fusionTier: null,
      terminalUi: false,
    });
    // A hand-edited value must never turn "allow all" on.
    expect((await rehydrateWith({ copilot: { ...COPILOT_BLOB, allowAll: 'yes' } })).copilot).toBeNull();
    expect((await rehydrateWith({ copilot: { ...COPILOT_BLOB, sandbox: 'yes' } })).copilot).toBeNull();
    // The agent refuses a launch with a tier it does not know.
    expect((await rehydrateWith({ copilot: { ...COPILOT_BLOB, fusionTier: 'ultra' } })).copilot).toBeNull();
    expect((await rehydrateWith({ copilot: [COPILOT_BLOB] })).copilot).toBeNull();
    expect((await rehydrateWith({ claude: CLAUDE_BLOB })).copilot).toBeNull();
  });

  it('restores the Cursor bucket, defaults a missing key and voids a wrong-typed one', async () => {
    expect((await rehydrateWith({ cursor: CURSOR_BLOB })).cursor).toEqual(CURSOR_BLOB);
    expect((await rehydrateWith({ cursor: { force: true } })).cursor).toEqual({
      force: true,
      terminalUi: false,
    });
    // A hand-edited value must never turn "run everything" on.
    expect((await rehydrateWith({ cursor: { ...CURSOR_BLOB, force: 'yes' } })).cursor).toBeNull();
    expect((await rehydrateWith({ cursor: { ...CURSOR_BLOB, terminalUi: 1 } })).cursor).toBeNull();
    expect((await rehydrateWith({ cursor: [CURSOR_BLOB] })).cursor).toBeNull();
    expect((await rehydrateWith({ claude: CLAUDE_BLOB })).cursor).toBeNull();
    // The Copilot bucket never fills the Cursor one.
    expect((await rehydrateWith({ copilot: COPILOT_BLOB })).cursor).toBeNull();
  });

  it('restores the Junie bucket, defaults a missing key and voids a wrong-typed one', async () => {
    expect((await rehydrateWith({ junie: JUNIE_BLOB })).junie).toEqual(JUNIE_BLOB);
    expect((await rehydrateWith({ junie: { planMode: true } })).junie).toEqual({
      planMode: true,
      brave: false,
      terminalUi: false,
    });
    // A hand-edited value must never turn Brave mode on.
    expect((await rehydrateWith({ junie: { ...JUNIE_BLOB, brave: 'yes' } })).junie).toBeNull();
    expect((await rehydrateWith({ junie: { ...JUNIE_BLOB, planMode: 1 } })).junie).toBeNull();
    expect((await rehydrateWith({ junie: [JUNIE_BLOB] })).junie).toBeNull();
    // The Cursor bucket never fills the Junie one.
    expect((await rehydrateWith({ cursor: CURSOR_BLOB })).junie).toBeNull();
  });

  it('restores the Pi bucket, defaults a missing key and voids a wrong-typed one', async () => {
    expect((await rehydrateWith({ pi: PI_BLOB })).pi).toEqual(PI_PREFS);
    expect((await rehydrateWith({ pi: {} })).pi).toEqual({ terminalUi: false, codeMode: false });
    expect((await rehydrateWith({ pi: { terminalUi: 'yes' } })).pi).toBeNull();
    expect((await rehydrateWith({ pi: [PI_BLOB] })).pi).toBeNull();
    expect((await rehydrateWith({ copilot: COPILOT_BLOB })).pi).toBeNull();
  });

  it('rejects a bucket that is not a plain object', async () => {
    expect((await rehydrateWith({ claude: [CLAUDE_BLOB] })).claude).toBeNull();
    expect((await rehydrateWith({ claude: 'sonnet' })).claude).toBeNull();
    expect((await rehydrateWith({ codex: null })).codex).toBeNull();
  });

  it('keeps only a usable workspace name', async () => {
    expect((await rehydrateWith({ lastProjectName: 42 })).lastWorkspaceName).toBeNull();
    expect((await rehydrateWith({ lastProjectName: '' })).lastWorkspaceName).toBeNull();
  });

  it('stores the workspace name under its pre-rename key', () => {
    useLaunchPrefsStore.getState().setLastWorkspaceName('mobaide');

    const written = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? '{}') as {
      state: Record<string, unknown>;
    };
    expect(written.state.lastProjectName).toBe('mobaide');
    expect('lastWorkspaceName' in written.state).toBe(false);
  });

  it('drops keys the persisted envelope has no slot for', async () => {
    await rehydrateWith({ claude: CLAUDE_BLOB, worktree: true, lastAgentId: 'a1' });

    const state = useLaunchPrefsStore.getState();
    expect(state.claude).toEqual(CLAUDE_PREFS);
    expect('worktree' in state).toBe(false);
    expect('lastAgentId' in state).toBe(false);
  });

  it('keeps the store usable when storage holds malformed JSON', async () => {
    window.localStorage.setItem(STORAGE_KEY, '{not json');

    await useLaunchPrefsStore.persist.rehydrate();

    expect(readLaunchPrefs()).toEqual({
      claude: null,
      autoScan: null,
      codex: null,
      antigravity: null,
      opencode: null,
      copilot: null,
      cursor: null,
      junie: null,
      pi: null,
      richAnswers: {},
      lastWorkspaceName: null,
    });
    useLaunchPrefsStore.getState().setLastWorkspaceName('mobaide');
    expect(readLaunchPrefs().lastWorkspaceName).toBe('mobaide');
  });
});

describe('Code Mode hydration', () => {
  it('restores each agent’s own default for a blob saved before the toggle existed', async () => {
    // CLAUDE_BLOB, PI_BLOB and this OpenCode blob all predate `codeMode`.
    const prefs = await rehydrateWith({
      claude: CLAUDE_BLOB,
      opencode: { autoApprove: true, terminalUi: false },
      pi: PI_BLOB,
    });

    expect(prefs.claude?.codeMode).toBe(false);
    // On, like OpenCode 2 itself: an upgrade must not turn it off.
    expect(prefs.opencode?.codeMode).toBe(true);
    expect(prefs.pi?.codeMode).toBe(false);
  });

  it('keeps a stored choice that differs from the default', async () => {
    const prefs = await rehydrateWith({
      claude: { ...CLAUDE_BLOB, codeMode: true },
      opencode: { autoApprove: false, terminalUi: false, codeMode: false },
      pi: { ...PI_BLOB, codeMode: true },
    });

    expect(prefs.claude?.codeMode).toBe(true);
    expect(prefs.opencode?.codeMode).toBe(false);
    expect(prefs.pi?.codeMode).toBe(true);
  });

  it('voids the bucket for a wrong-typed codeMode rather than coercing it', async () => {
    const prefs = await rehydrateWith({
      claude: { ...CLAUDE_BLOB, codeMode: 'on' },
      opencode: { autoApprove: false, terminalUi: false, codeMode: 0 },
      pi: { ...PI_BLOB, codeMode: 'yes' },
    });

    expect(prefs.claude).toBeNull();
    expect(prefs.opencode).toBeNull();
    expect(prefs.pi).toBeNull();
  });
});

describe('Rich answers', () => {
  it('keeps the choices an older build saved in the Claude Code and Codex blobs', async () => {
    const prefs = await rehydrateWith({
      claude: { ...CLAUDE_BLOB, richAnswers: true },
      codex: { ...CODEX_BLOB, richAnswers: false },
      autoScan: { ...CLAUDE_BLOB, richAnswers: true },
    });

    expect(prefs.richAnswers).toEqual({ claude: true, codex: false });
    expect(prefs.claude).toEqual(CLAUDE_PREFS);
    expect(prefs.codex).toEqual(CODEX_BLOB);

    // The first write of this build drops the old fields, so the map must carry them from then on.
    useLaunchPrefsStore.getState().setLaunchPrefs({ kind: 'pi', prefs: PI_PREFS, richAnswers: true });
    await useLaunchPrefsStore.persist.rehydrate();

    expect(readLaunchPrefs().richAnswers).toEqual({ claude: true, codex: false, pi: true });
  });

  it('prefers the map to an older blob, and leaves an agent without any choice out', async () => {
    const prefs = await rehydrateWith({
      claude: { ...CLAUDE_BLOB, richAnswers: true },
      codex: CODEX_BLOB,
      richAnswers: { claude: false, cursor: true },
    });

    expect(prefs.richAnswers).toEqual({ claude: false, cursor: true });
  });

  it('drops a wrong-typed choice rather than coercing it', async () => {
    const prefs = await rehydrateWith({
      claude: { ...CLAUDE_BLOB, richAnswers: 'on' },
      richAnswers: { junie: 1, opencode: true },
    });

    expect(prefs.richAnswers).toEqual({ opencode: true });
    expect((await rehydrateWith({ richAnswers: ['claude'] })).richAnswers).toEqual({});
  });

  it('files the choice of the launched agent only, and none for Auto Scan', () => {
    const { setLaunchPrefs } = useLaunchPrefsStore.getState();
    setLaunchPrefs({ kind: 'cursor', prefs: CURSOR_BLOB, richAnswers: true });
    setLaunchPrefs({ kind: 'junie', prefs: JUNIE_BLOB, richAnswers: false });
    setLaunchPrefs({ kind: 'autoScan', prefs: CLAUDE_DEFAULTS });

    expect(readLaunchPrefs().richAnswers).toEqual({ cursor: true, junie: false });
  });
});

describe('writes', () => {
  it('files a snapshot under its own slot and reads it back through the sanitiser', async () => {
    useLaunchPrefsStore
      .getState()
      .setLaunchPrefs({ kind: 'autoScan', prefs: { ...CLAUDE_DEFAULTS, skipPermissions: false } });
    useLaunchPrefsStore
      .getState()
      .setLaunchPrefs({ kind: 'codex', prefs: { ...CODEX_BLOB, reasoningEffort: null } });
    const written = window.localStorage.getItem(STORAGE_KEY);

    // Round-trip what the wizard actually writes: a blank append-system-prompt,
    // a stored `false` for a flag that defaults to `true`, and a null reasoning
    // effort all have to survive the store's own read-side validation.
    useLaunchPrefsStore.setState({ autoScan: null, codex: null });
    window.localStorage.setItem(STORAGE_KEY, written ?? '');
    await useLaunchPrefsStore.persist.rehydrate();

    const prefs = readLaunchPrefs();
    expect(prefs.autoScan).toEqual({ ...CLAUDE_DEFAULTS, skipPermissions: false });
    expect(prefs.codex).toEqual({ ...CODEX_BLOB, reasoningEffort: null });
    expect(prefs.claude).toBeNull();
  });
});

describe('Copilot writes', () => {
  it('files the Copilot snapshot under its own slot and reads it back', async () => {
    useLaunchPrefsStore.getState().setLaunchPrefs({ kind: 'copilot', prefs: COPILOT_BLOB });
    const written = window.localStorage.getItem(STORAGE_KEY);

    useLaunchPrefsStore.setState({ copilot: null });
    window.localStorage.setItem(STORAGE_KEY, written ?? '');
    await useLaunchPrefsStore.persist.rehydrate();

    const prefs = readLaunchPrefs();
    expect(prefs.copilot).toEqual(COPILOT_BLOB);
    expect(prefs.claude).toBeNull();
    expect(prefs.antigravity).toBeNull();
  });
});

describe('Cursor writes', () => {
  it('files the Cursor snapshot under its own slot and reads it back', async () => {
    useLaunchPrefsStore.getState().setLaunchPrefs({ kind: 'cursor', prefs: CURSOR_BLOB });
    const written = window.localStorage.getItem(STORAGE_KEY);

    useLaunchPrefsStore.setState({ cursor: null });
    window.localStorage.setItem(STORAGE_KEY, written ?? '');
    await useLaunchPrefsStore.persist.rehydrate();

    const prefs = readLaunchPrefs();
    expect(prefs.cursor).toEqual(CURSOR_BLOB);
    expect(prefs.copilot).toBeNull();
    expect(prefs.claude).toBeNull();
  });
});

describe('Junie writes', () => {
  it('files the Junie snapshot under its own slot and reads it back', async () => {
    useLaunchPrefsStore.getState().setLaunchPrefs({ kind: 'junie', prefs: JUNIE_BLOB });
    const written = window.localStorage.getItem(STORAGE_KEY);

    useLaunchPrefsStore.setState({ junie: null });
    window.localStorage.setItem(STORAGE_KEY, written ?? '');
    await useLaunchPrefsStore.persist.rehydrate();

    const prefs = readLaunchPrefs();
    expect(prefs.junie).toEqual(JUNIE_BLOB);
    expect(prefs.cursor).toBeNull();
    expect(prefs.claude).toBeNull();
  });
});

describe('Pi writes', () => {
  it('files the Pi snapshot under its own slot and reads it back', async () => {
    useLaunchPrefsStore.getState().setLaunchPrefs({ kind: 'pi', prefs: PI_PREFS });
    const written = window.localStorage.getItem(STORAGE_KEY);

    useLaunchPrefsStore.setState({ pi: null });
    window.localStorage.setItem(STORAGE_KEY, written ?? '');
    await useLaunchPrefsStore.persist.rehydrate();

    const prefs = readLaunchPrefs();
    expect(prefs.pi).toEqual(PI_PREFS);
    expect(prefs.copilot).toBeNull();
    expect(prefs.claude).toBeNull();
  });
});

describe('when storage refuses', () => {
  it('lets the failure out of the setter, so the call site has to catch it', () => {
    const prefs = { ...CLAUDE_DEFAULTS, model: 'sonnet' };
    vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => {
      throw new Error('quota exceeded');
    });

    // Unlike `recentPaths`, which wraps its own writes, `persist` calls
    // `setItem` on every `set` unguarded. The wizard files these prefs from a
    // mutation's `onSuccess`, where TanStack routes a throw to `onError` — a
    // full private-mode or over-quota profile would report an already-created
    // session as a failed launch — which is what the try/catch there is for.
    expect(() => {
      useLaunchPrefsStore.getState().setLaunchPrefs({ kind: 'claude', prefs });
    }).toThrow('quota exceeded');
    // Catching it costs only durability: the in-memory half already landed.
    expect(readLaunchPrefs().claude).toEqual(prefs);
  });
});
