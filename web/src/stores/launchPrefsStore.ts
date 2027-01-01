/**
 * The launch options each kind of session was last **successfully** started
 * with, re-applied as the create wizard's starting point.
 *
 * Mirrors Android's `PreferencesStore` `last_used_*_options` blobs and iOS's
 * identical `UserDefaults` keys field for field, including the deliberate
 * omissions: worktree/branch, Antigravity `add_dirs` and the Auto Scan initial
 * prompt are per-session, not reusable defaults, so none of them are here.
 *
 * **Global, not per agent** — mobile's scoping, kept on purpose. A model, an
 * effort or an autonomy preset is a preference about how the user likes to
 * work, not a fact about a machine, so a second agent should inherit it rather
 * than start from defaults. It also means nothing has to be re-seeded when the
 * router keeps one wizard instance across a change of `:agentId`, which is the
 * hazard that forces `recentPaths` to read through an effect.
 *
 * Not purged at sign-out, again matching both mobile clients — unlike
 * `recentPaths`, which names directories on the user's workstation.
 */
import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import {
  CLAUDE_EFFORTS,
  CODEX_APPROVALS,
  CODEX_SANDBOXES,
  COPILOT_FUSION_TIERS,
  type CopilotFusionTier,
} from '../protocol/dto/sessionCreate';

type ClaudeEffort = (typeof CLAUDE_EFFORTS)[number];
type CodexSandbox = (typeof CODEX_SANDBOXES)[number];
type CodexApproval = (typeof CODEX_APPROVALS)[number];
/** Free-form like the wire field — see `isCodexReasoningEffort` below. */
type CodexReasoningEffort = string;

/** Android `ClaudeLaunchPrefs`, iOS `ClaudeLaunchPrefs`. Backs two independent buckets. */
export interface ClaudeLaunchPrefs {
  model: string | null;
  effort: ClaudeEffort;
  fastMode: boolean;
  ultracode: boolean;
  appendSystemPrompt: string;
  skipPermissions: boolean;
  noMemory: boolean;
  /** Only meaningful in the Auto Scan bucket, as on both mobile clients. */
  planMode: boolean;
  debug: boolean;
  focusMode: boolean;
  /** Claude Code's "Terminal UI" toggle; a blob from before it existed reads as off. */
  terminalUi: boolean;
  /** Claude Code's experimental Code Mode; only the Claude Code bucket uses it. */
  codeMode: boolean;
}

/** Android `CodexLaunchPrefs`, iOS `CodexLaunchPrefs`. */
export interface CodexLaunchPrefs {
  model: string | null;
  sandbox: CodexSandbox;
  approval: CodexApproval;
  fullAuto: boolean;
  /** Codex Auto review; a blob from before it existed reads as off. */
  autoReview: boolean;
  /**
   * Nullable here, a plain `String` on both mobile clients — the one shape
   * deviation. Web's control has a real third state (`null` renders "Agent
   * default"), so coercing it to `"high"` on the way to storage would destroy a
   * selection the user can actually make. Nothing about this blob crosses the
   * wire or a device boundary, so the wider type costs no interop.
   */
  reasoningEffort: CodexReasoningEffort | null;
  /** Codex's "Terminal UI" toggle; a blob from before it existed reads as off. */
  terminalUi: boolean;
}

/** Android `AntigravityLaunchPrefs`, iOS `AntigravityLaunchPrefs`. */
export interface AntigravityLaunchPrefs {
  model: string | null;
  skipPermissions: boolean;
  sandbox: boolean;
  /** Antigravity's "Terminal UI" toggle; a blob from before it existed reads as off. */
  terminalUi: boolean;
}

/** Android `OpenCodeLaunchPrefs`, iOS `OpenCodeLaunchPrefs`. */
export interface OpenCodeLaunchPrefs {
  autoApprove: boolean;
  terminalUi: boolean;
  /** OpenCode 2's Code Mode; on by default, like OpenCode itself. */
  codeMode: boolean;
}

/** Android `CopilotLaunchPrefs`, iOS `CopilotLaunchPrefs`. */
export interface CopilotLaunchPrefs {
  allowAll: boolean;
  sandbox: boolean;
  /** `null` is Off; a blob from before it existed reads as Off. */
  fusionTier: CopilotFusionTier | null;
  terminalUi: boolean;
}

/** Android `CursorLaunchPrefs`, iOS `CursorLaunchPrefs`. */
export interface CursorLaunchPrefs {
  force: boolean;
  terminalUi: boolean;
}

/** Android `JunieLaunchPrefs`, iOS `JunieLaunchPrefs`. */
export interface JunieLaunchPrefs {
  planMode: boolean;
  brave: boolean;
  terminalUi: boolean;
}

/** Android `PiLaunchPrefs`, iOS `PiLaunchPrefs`. */
export interface PiLaunchPrefs {
  terminalUi: boolean;
  /** Pi's `codemode` tool. */
  codeMode: boolean;
}

/**
 * The "Rich answers (beta)" choice of each agent kind's chats, by wire kind; a
 * kind without an entry is off. One map for every kind, so an agent that gains
 * the feature needs no field of its own.
 */
export type RichAnswersPrefs = Readonly<Record<string, boolean>>;

/**
 * The data half of the store. A `null` bucket means "never launched", which is
 * what keeps Auto Scan's `skipPermissions` default of `true` alive for a fresh
 * profile while still letting a stored `false` win.
 */
export interface LaunchPrefs {
  claude: ClaudeLaunchPrefs | null;
  autoScan: ClaudeLaunchPrefs | null;
  codex: CodexLaunchPrefs | null;
  antigravity: AntigravityLaunchPrefs | null;
  opencode: OpenCodeLaunchPrefs | null;
  copilot: CopilotLaunchPrefs | null;
  cursor: CursorLaunchPrefs | null;
  junie: JunieLaunchPrefs | null;
  pi: PiLaunchPrefs | null;
  richAnswers: RichAnswersPrefs;
  lastWorkspaceName: string | null;
}

export type ClaudePrefsBucketId = 'claude' | 'autoScan';

/**
 * One bucket's worth of options, tagged with the slot it belongs in.
 * `richAnswers` is the kind's "Rich answers (beta)" choice; Auto Scan has none.
 */
export type LaunchPrefsSnapshot = { richAnswers?: boolean } & (
  | { kind: ClaudePrefsBucketId; prefs: ClaudeLaunchPrefs }
  | { kind: 'codex'; prefs: CodexLaunchPrefs }
  | { kind: 'antigravity'; prefs: AntigravityLaunchPrefs }
  | { kind: 'opencode'; prefs: OpenCodeLaunchPrefs }
  | { kind: 'copilot'; prefs: CopilotLaunchPrefs }
  | { kind: 'cursor'; prefs: CursorLaunchPrefs }
  | { kind: 'junie'; prefs: JunieLaunchPrefs }
  | { kind: 'pi'; prefs: PiLaunchPrefs }
);

interface LaunchPrefsState extends LaunchPrefs {
  setLaunchPrefs: (snapshot: LaunchPrefsSnapshot) => void;
  setLastWorkspaceName: (name: string) => void;
}

/*
 * The constants below are the **mobile data-class defaults**, reached
 * only when a stored blob omits a key — Kotlin's `encodeDefaults` /
 * `ignoreUnknownKeys` and Swift's `decodeIfPresent ?? default`. They are
 * deliberately *not* the wizard's UI defaults, which `INITIAL_WIZARD_STATE` in
 * `routes/sessions/create/wizardState.ts` owns and which supply every value
 * when a bucket is absent or voided. The two agree field for field except one:
 * Auto Scan's `skipPermissions` is `true` in the wizard (a scan runs
 * unattended) and `false` here, because Android and iOS share one
 * `ClaudeLaunchPrefs` type across both buckets. Keeping them separate is what
 * reproduces that asymmetry; `stores/` cannot import `routes/` in any case.
 * They are exported only so the guard that pins that relationship can live on
 * the routes side, where both halves are importable.
 */
export const CLAUDE_PREFS_DEFAULTS: ClaudeLaunchPrefs = {
  model: null,
  effort: 'high',
  fastMode: false,
  ultracode: false,
  appendSystemPrompt: '',
  skipPermissions: false,
  noMemory: false,
  planMode: false,
  debug: false,
  // On for both buckets, so a blob saved before the toggle existed restores focus view.
  focusMode: true,
  terminalUi: false,
  codeMode: false,
};

export const CODEX_PREFS_DEFAULTS: CodexLaunchPrefs = {
  model: null,
  sandbox: 'workspace-write',
  approval: 'on-request',
  fullAuto: false,
  autoReview: false,
  reasoningEffort: 'high',
  terminalUi: false,
};

export const ANTIGRAVITY_PREFS_DEFAULTS: AntigravityLaunchPrefs = {
  model: null,
  skipPermissions: false,
  sandbox: false,
  terminalUi: false,
};

export const OPENCODE_PREFS_DEFAULTS: OpenCodeLaunchPrefs = {
  autoApprove: false,
  terminalUi: false,
  codeMode: true,
};

export const COPILOT_PREFS_DEFAULTS: CopilotLaunchPrefs = {
  allowAll: false,
  sandbox: false,
  fusionTier: null,
  terminalUi: false,
};

export const CURSOR_PREFS_DEFAULTS: CursorLaunchPrefs = {
  force: false,
  terminalUi: false,
};

export const JUNIE_PREFS_DEFAULTS: JunieLaunchPrefs = {
  planMode: false,
  brave: false,
  terminalUi: false,
};

export const PI_PREFS_DEFAULTS: PiLaunchPrefs = {
  terminalUi: false,
  codeMode: false,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isBoolean(value: unknown): value is boolean {
  return typeof value === 'boolean';
}

function isString(value: unknown): value is string {
  return typeof value === 'string';
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function memberOf<T extends string>(vocabulary: readonly T[]) {
  return (value: unknown): value is T =>
    typeof value === 'string' && (vocabulary as readonly string[]).includes(value);
}

const isClaudeEffort = memberOf(CLAUDE_EFFORTS);
const isCodexSandbox = memberOf(CODEX_SANDBOXES);
const isCodexApproval = memberOf(CODEX_APPROVALS);
const isCopilotFusionTier = memberOf(COPILOT_FUSION_TIERS);

function isNullableCopilotFusionTier(value: unknown): value is CopilotFusionTier | null {
  return value === null || isCopilotFusionTier(value);
}

/**
 * Any string validates, not just `CODEX_REASONING_EFFORTS`: the vocabulary is
 * agent-enumerated per model (`capabilities.cli.codex.model_details`), so a
 * persisted catalog effort like `ultra` must restore rather than void the
 * bucket the next time the wizard opens.
 */
function isCodexReasoningEffort(value: unknown): value is CodexReasoningEffort | null {
  return isNullableString(value);
}

/**
 * One field of a stored blob: the saved value when it validates, the default
 * when the key is absent, `undefined` when it is present but wrong.
 *
 * The two halves are the two things the mobile decoders do. A missing key takes
 * the data-class default, matching Kotlin's `encodeDefaults`/`ignoreUnknownKeys`
 * and Swift's `decodeIfPresent ?? default`, so a blob written by an older build
 * still restores. A present-but-wrong value instead voids the **whole** bucket
 * (see the callers), because a typed `@Serializable` / `Codable` decode fails
 * outright rather than salvaging the readable fields — the same rule
 * `recentPaths.ts` already applies to its array members.
 *
 * `Object.hasOwn` rather than `in`, so a key inherited from `Object.prototype`
 * cannot stand in for one the blob never carried.
 */
function field<T>(
  source: Record<string, unknown>,
  key: string,
  fallback: T,
  accept: (value: unknown) => value is T,
): T | undefined {
  if (!Object.hasOwn(source, key)) return fallback;
  const raw = source[key];
  return accept(raw) ? raw : undefined;
}

function sanitizeClaudePrefs(raw: unknown): ClaudeLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const model = field(raw, 'model', CLAUDE_PREFS_DEFAULTS.model, isNullableString);
  const effort = field(raw, 'effort', CLAUDE_PREFS_DEFAULTS.effort, isClaudeEffort);
  const fastMode = field(raw, 'fastMode', CLAUDE_PREFS_DEFAULTS.fastMode, isBoolean);
  const ultracode = field(raw, 'ultracode', CLAUDE_PREFS_DEFAULTS.ultracode, isBoolean);
  const appendSystemPrompt = field(
    raw,
    'appendSystemPrompt',
    CLAUDE_PREFS_DEFAULTS.appendSystemPrompt,
    isString,
  );
  const skipPermissions = field(
    raw,
    'skipPermissions',
    CLAUDE_PREFS_DEFAULTS.skipPermissions,
    isBoolean,
  );
  const noMemory = field(raw, 'noMemory', CLAUDE_PREFS_DEFAULTS.noMemory, isBoolean);
  const planMode = field(raw, 'planMode', CLAUDE_PREFS_DEFAULTS.planMode, isBoolean);
  const debug = field(raw, 'debug', CLAUDE_PREFS_DEFAULTS.debug, isBoolean);
  const focusMode = field(raw, 'focusMode', CLAUDE_PREFS_DEFAULTS.focusMode, isBoolean);
  const terminalUi = field(raw, 'terminalUi', CLAUDE_PREFS_DEFAULTS.terminalUi, isBoolean);
  const codeMode = field(raw, 'codeMode', CLAUDE_PREFS_DEFAULTS.codeMode, isBoolean);
  if (
    model === undefined ||
    effort === undefined ||
    fastMode === undefined ||
    ultracode === undefined ||
    appendSystemPrompt === undefined ||
    skipPermissions === undefined ||
    noMemory === undefined ||
    planMode === undefined ||
    debug === undefined ||
    focusMode === undefined ||
    terminalUi === undefined ||
    codeMode === undefined
  ) {
    return null;
  }
  return {
    model,
    effort,
    fastMode,
    ultracode,
    appendSystemPrompt,
    skipPermissions,
    noMemory,
    planMode,
    debug,
    focusMode,
    terminalUi,
    codeMode,
  };
}

function sanitizeCodexPrefs(raw: unknown): CodexLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const model = field(raw, 'model', CODEX_PREFS_DEFAULTS.model, isNullableString);
  const sandbox = field(raw, 'sandbox', CODEX_PREFS_DEFAULTS.sandbox, isCodexSandbox);
  // Codex retired `untrusted`; keep the rest of an older blob and read it as `on-request`.
  const approval =
    raw.approval === 'untrusted'
      ? 'on-request'
      : field(raw, 'approval', CODEX_PREFS_DEFAULTS.approval, isCodexApproval);
  const fullAuto = field(raw, 'fullAuto', CODEX_PREFS_DEFAULTS.fullAuto, isBoolean);
  const autoReview = field(raw, 'autoReview', CODEX_PREFS_DEFAULTS.autoReview, isBoolean);
  const reasoningEffort = field(
    raw,
    'reasoningEffort',
    CODEX_PREFS_DEFAULTS.reasoningEffort,
    isCodexReasoningEffort,
  );
  const terminalUi = field(raw, 'terminalUi', CODEX_PREFS_DEFAULTS.terminalUi, isBoolean);
  if (
    model === undefined ||
    sandbox === undefined ||
    approval === undefined ||
    fullAuto === undefined ||
    autoReview === undefined ||
    reasoningEffort === undefined ||
    terminalUi === undefined
  ) {
    return null;
  }
  return { model, sandbox, approval, fullAuto, autoReview, reasoningEffort, terminalUi };
}

function sanitizeAntigravityPrefs(raw: unknown): AntigravityLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const model = field(raw, 'model', ANTIGRAVITY_PREFS_DEFAULTS.model, isNullableString);
  const skipPermissions = field(
    raw,
    'skipPermissions',
    ANTIGRAVITY_PREFS_DEFAULTS.skipPermissions,
    isBoolean,
  );
  const sandbox = field(raw, 'sandbox', ANTIGRAVITY_PREFS_DEFAULTS.sandbox, isBoolean);
  const terminalUi = field(raw, 'terminalUi', ANTIGRAVITY_PREFS_DEFAULTS.terminalUi, isBoolean);
  if (
    model === undefined ||
    skipPermissions === undefined ||
    sandbox === undefined ||
    terminalUi === undefined
  ) {
    return null;
  }
  // The interlock is re-applied where the bucket meets the wizard, not here:
  // storage should keep what was launched, and a stored pair is unreachable
  // anyway because the reducer excludes the two switches.
  return { model, skipPermissions, sandbox, terminalUi };
}

function sanitizeOpenCodePrefs(raw: unknown): OpenCodeLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const autoApprove = field(raw, 'autoApprove', OPENCODE_PREFS_DEFAULTS.autoApprove, isBoolean);
  const terminalUi = field(raw, 'terminalUi', OPENCODE_PREFS_DEFAULTS.terminalUi, isBoolean);
  const codeMode = field(raw, 'codeMode', OPENCODE_PREFS_DEFAULTS.codeMode, isBoolean);
  if (autoApprove === undefined || terminalUi === undefined || codeMode === undefined) return null;
  return { autoApprove, terminalUi, codeMode };
}

function sanitizeCopilotPrefs(raw: unknown): CopilotLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const allowAll = field(raw, 'allowAll', COPILOT_PREFS_DEFAULTS.allowAll, isBoolean);
  const sandbox = field(raw, 'sandbox', COPILOT_PREFS_DEFAULTS.sandbox, isBoolean);
  const fusionTier = field(
    raw,
    'fusionTier',
    COPILOT_PREFS_DEFAULTS.fusionTier,
    isNullableCopilotFusionTier,
  );
  const terminalUi = field(raw, 'terminalUi', COPILOT_PREFS_DEFAULTS.terminalUi, isBoolean);
  if (
    allowAll === undefined ||
    sandbox === undefined ||
    fusionTier === undefined ||
    terminalUi === undefined
  ) {
    return null;
  }
  return { allowAll, sandbox, fusionTier, terminalUi };
}

function sanitizeCursorPrefs(raw: unknown): CursorLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const force = field(raw, 'force', CURSOR_PREFS_DEFAULTS.force, isBoolean);
  const terminalUi = field(raw, 'terminalUi', CURSOR_PREFS_DEFAULTS.terminalUi, isBoolean);
  if (force === undefined || terminalUi === undefined) return null;
  return { force, terminalUi };
}

function sanitizeJuniePrefs(raw: unknown): JunieLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const planMode = field(raw, 'planMode', JUNIE_PREFS_DEFAULTS.planMode, isBoolean);
  const brave = field(raw, 'brave', JUNIE_PREFS_DEFAULTS.brave, isBoolean);
  const terminalUi = field(raw, 'terminalUi', JUNIE_PREFS_DEFAULTS.terminalUi, isBoolean);
  if (planMode === undefined || brave === undefined || terminalUi === undefined) return null;
  return { planMode, brave, terminalUi };
}

function sanitizePiPrefs(raw: unknown): PiLaunchPrefs | null {
  if (!isRecord(raw)) return null;
  const terminalUi = field(raw, 'terminalUi', PI_PREFS_DEFAULTS.terminalUi, isBoolean);
  const codeMode = field(raw, 'codeMode', PI_PREFS_DEFAULTS.codeMode, isBoolean);
  if (terminalUi === undefined || codeMode === undefined) return null;
  return { terminalUi, codeMode };
}

/** The kinds that kept the choice as `richAnswers` in their own blob before the map existed. */
const LEGACY_RICH_ANSWERS_KINDS = ['claude', 'codex'] as const;

/** The stored map, with a choice from before it existed for a kind it does not name yet. */
function sanitizeRichAnswers(saved: Record<string, unknown>): RichAnswersPrefs {
  const legacy = LEGACY_RICH_ANSWERS_KINDS.map((kind): [string, unknown] => {
    const blob = saved[kind];
    return [kind, isRecord(blob) ? blob.richAnswers : undefined];
  });
  const stored = isRecord(saved.richAnswers) ? Object.entries(saved.richAnswers) : [];
  const entries = [...legacy, ...stored].filter((entry): entry is [string, boolean] =>
    isBoolean(entry[1]),
  );
  return Object.fromEntries(entries);
}

/**
 * The persisted key of `lastWorkspaceName`. It keeps its pre-rename value so a
 * browser that saved a workspace before the rename still finds it.
 */
const LAST_WORKSPACE_STORAGE_KEY = 'lastProjectName';

export const useLaunchPrefsStore = create<LaunchPrefsState>()(
  persist(
    (set, get) => ({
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
      setLaunchPrefs: (snapshot) => {
        // In the same `set` as the bucket: a refused write throws after the first one.
        const rich =
          snapshot.richAnswers === undefined
            ? {}
            : { richAnswers: { ...get().richAnswers, [snapshot.kind]: snapshot.richAnswers } };
        switch (snapshot.kind) {
          case 'claude':
            set({ claude: snapshot.prefs, ...rich });
            return;
          case 'autoScan':
            set({ autoScan: snapshot.prefs });
            return;
          case 'codex':
            set({ codex: snapshot.prefs, ...rich });
            return;
          case 'antigravity':
            set({ antigravity: snapshot.prefs, ...rich });
            return;
          case 'opencode':
            set({ opencode: snapshot.prefs, ...rich });
            return;
          case 'copilot':
            set({ copilot: snapshot.prefs, ...rich });
            return;
          case 'cursor':
            set({ cursor: snapshot.prefs, ...rich });
            return;
          case 'junie':
            set({ junie: snapshot.prefs, ...rich });
            return;
          case 'pi':
            set({ pi: snapshot.prefs, ...rich });
        }
      },
      setLastWorkspaceName: (lastWorkspaceName) => {
        set({ lastWorkspaceName });
      },
    }),
    {
      name: 'mobaide-launch-prefs',
      partialize: ({ lastWorkspaceName, ...rest }) => ({
        ...rest,
        [LAST_WORKSPACE_STORAGE_KEY]: lastWorkspaceName,
      }),
      // Same untrusted-boundary rule as `themeStore` and `lastSessionStore`:
      // every field is read out by name and validated rather than spread in, so
      // a hand-edited value cannot reach the wizard and a retired key from an
      // older build is dropped instead of lingering.
      merge: (persisted, current) => {
        const saved = isRecord(persisted) ? persisted : {};
        const lastWorkspaceName = saved[LAST_WORKSPACE_STORAGE_KEY];
        return {
          ...current,
          claude: sanitizeClaudePrefs(saved.claude),
          autoScan: sanitizeClaudePrefs(saved.autoScan),
          codex: sanitizeCodexPrefs(saved.codex),
          antigravity: sanitizeAntigravityPrefs(saved.antigravity),
          opencode: sanitizeOpenCodePrefs(saved.opencode),
          copilot: sanitizeCopilotPrefs(saved.copilot),
          cursor: sanitizeCursorPrefs(saved.cursor),
          junie: sanitizeJuniePrefs(saved.junie),
          pi: sanitizePiPrefs(saved.pi),
          richAnswers: sanitizeRichAnswers(saved),
          lastWorkspaceName:
            typeof lastWorkspaceName === 'string' && lastWorkspaceName !== ''
              ? lastWorkspaceName
              : null,
        };
      },
    },
  ),
);

/** Non-reactive read, for the wizard's reducer initializer and prefill effect. */
export function readLaunchPrefs(): LaunchPrefs {
  const {
    claude,
    autoScan,
    codex,
    antigravity,
    opencode,
    copilot,
    cursor,
    junie,
    pi,
    richAnswers,
    lastWorkspaceName,
  } = useLaunchPrefsStore.getState();
  return {
    claude,
    autoScan,
    codex,
    antigravity,
    opencode,
    copilot,
    cursor,
    junie,
    pi,
    richAnswers,
    lastWorkspaceName,
  };
}
