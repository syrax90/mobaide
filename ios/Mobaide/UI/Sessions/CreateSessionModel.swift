import Foundation
import Observation

/// Create-session wizard state (Android `CreateSessionViewModel`). Builds
/// byte-identical `CreateSessionRequest`s: managed CLIs carry worktree/branch
/// inside their options block, shell and custom agent types carry them on the
/// top-level request, and custom paths always force worktree off.
///
/// Auto Scan is the one mode that does not create a session: it POSTs
/// `/api/autoscan/start` through `AutoScanRepository` and navigates to the
/// live monitor, so it has its own submit path (`startAutoScan`), its own
/// option bucket, and its own nav stream. Against an agent with
/// `capabilities.autoscan` its source, filter and agent choices live in
/// `autoScanSetup`.
@MainActor
@Observable
final class CreateSessionModel {
    enum Step: Equatable {
        case workspaceSelect
        case modePick
        case config
    }

    enum Mode: Hashable, Equatable {
        case standard
        case codex
        case antigravity
        case opencode
        case copilot
        case cursor
        case junie
        case pi
        case autoScan
        case shell
        /// A custom agent type of the account, or of a computer that keeps its
        /// own list, identified by its 12-hex id
        /// (the wire kind is `custom_<id>`). Holding only the id keeps the
        /// selection valid across renames and lets a remotely-deleted type
        /// surface the 404 at launch instead of silently falling back
        /// to a plain Terminal (a known Android bug, deliberately not
        /// mirrored).
        case custom(String)

        /// The static mode cards, in default order; custom-type cards follow.
        static let builtIn: [Mode] = [.standard, .codex, .antigravity, .opencode, .copilot, .cursor, .junie, .pi, .autoScan, .shell]

        /// The id `/api/session-mode-order` stores for this card.
        var orderId: String {
            switch self {
            case .standard: return "claude"
            case .codex: return "codex"
            case .antigravity: return "antigravity"
            case .opencode: return "opencode"
            case .copilot: return "copilot"
            case .cursor: return "cursor"
            case .junie: return "junie"
            case .pi: return "pi"
            case .autoScan: return "auto_scan"
            case .shell: return "shell"
            case .custom(let id): return "custom_\(id)"
            }
        }

        /// The agent kind on the wire, for the modes whose sessions can open in
        /// the chat view; nil for the others.
        var chatKind: String? {
            switch self {
            case .standard, .codex, .antigravity, .opencode, .copilot, .cursor, .junie, .pi: return orderId
            case .autoScan, .shell, .custom: return nil
            }
        }

        var isCustom: Bool {
            if case .custom = self { return true }
            return false
        }
    }

    /// Editor target for the custom-agent-type sheet — `create` or
    /// `edit(existing)` (same shape as `TemplateEditorTarget`).
    enum CustomTypeEditorTarget: Identifiable, Equatable {
        case create
        case edit(CustomAgentTypeDto)

        var id: String {
            switch self {
            case .create: return "__create__"
            case .edit(let type): return type.id
            }
        }

        var type: CustomAgentTypeDto? {
            if case .edit(let type) = self { return type }
            return nil
        }
    }

    /// The base-branch list for the selected stored workspace.
    enum WorktreeBasesState: Equatable {
        case idle
        case loading
        case loaded(WorktreeBasesResponse)
        case failed
    }

    enum WorkspaceSelection: Equatable {
        case none
        case stored(String)
        case customPath(String)
    }

    static let claudeModels = ["opus", "sonnet", "haiku", "fable"]
    static let codexModelsFallback = [
        "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
        "gpt-5.5", "gpt-5.4", "gpt-5.4-mini",
    ]
    /// Mirror of Android `ANTIGRAVITY_MODELS` — used until the `agy` capability
    /// probe supplies a live list, so model selection still works when the probe
    /// is unavailable ("Auto"/nil is always offered alongside these).
    static let antigravityModelsFallback = [
        "Gemini 3.5 Flash (Medium)", "Gemini 3.5 Flash (High)", "Gemini 3.5 Flash (Low)",
        "Gemini 3.1 Pro (Low)", "Gemini 3.1 Pro (High)",
        "Claude Sonnet 4.6 (Thinking)", "Claude Opus 4.6 (Thinking)", "GPT-OSS 120B (Medium)",
    ]
    static let reasoningEfforts = ["minimal", "low", "medium", "high"]
    static let codexSandboxes = ["read-only", "workspace-write", "danger-full-access"]
    static let codexApprovals = ["on-request", "never"]
    /// As the wire's `fusion_tier` spells them.
    static let copilotFusionTiers = ["standard", "high", "max"]

    private(set) var step: Step = .workspaceSelect
    private(set) var workspaces: [WorkspaceInfo] = [] {
        didSet { autoScanSetup.workspacesChanged(workspaces) }
    }
    private(set) var submitting = false
    var error: String?

    var selection: WorkspaceSelection = .none {
        didSet {
            if Self.storedName(selection) != Self.storedName(oldValue) { resetWorktreeBases() }
        }
    }
    var customPathDraft = ""
    private(set) var customPathError: String?
    /// Ad-hoc launch directories previously used against this agent,
    /// most-recent-first. Device-local and never sent on the wire.
    private(set) var recentCustomPaths: [String] = []
    var mode: Mode?

    // Custom agent types (proto-v7)
    private(set) var customTypes: [CustomAgentTypeDto] = []
    /// The account's mode-picker order (mode ids); empty = default order.
    private(set) var modeOrder: [String] = []
    /// The workspace order a save in flight carries, so a late answer to an
    /// earlier save cannot overwrite a newer drop.
    private var pendingWorkspaceOrder: [String]?
    private var workspaceOrderSaveTail: Task<Void, Never>?
    var typeEditorTarget: CustomTypeEditorTarget? {
        didSet { if typeEditorTarget != oldValue { typeEditorError = nil } }
    }
    private(set) var isSavingType = false
    var typeEditorError: String?
    var typeDeleteTarget: CustomAgentTypeDto?
    /// Ids of types whose DELETE is in flight, keyed per target (the
    /// `savesInFlight` pattern): the confirmation alert auto-dismisses on tap,
    /// so a second type can be confirmed while the first DELETE still awaits —
    /// a single boolean guard would silently drop that confirmed destructive
    /// action. A repeat confirm of the same type stays a no-op.
    private(set) var deletesInFlightTypeIds: Set<String> = []
    /// The connected computer keeps its own custom agent types: the cards,
    /// the editor and the launch use its list, not the account list.
    private(set) var typesAreLocal = false
    /// The account list of the relay has types. With an empty list on a
    /// computer that keeps its own, the picker says to add them again.
    private(set) var accountHasCustomTypes = false
    var showsCustomTypesMovedHint: Bool { typesAreLocal && customTypes.isEmpty && accountHasCustomTypes }

    private(set) var claudeAvailable: Bool?
    private(set) var codexAvailable: Bool?
    private(set) var antigravityAvailable: Bool?
    private(set) var opencodeAvailable: Bool?
    /// The probed agent predates OpenCode: it would open a plain shell for
    /// `cli = "opencode"`, so the card is disabled instead.
    private(set) var opencodeNeedsAgentUpdate = false
    private(set) var copilotAvailable: Bool?
    /// The probed agent predates Copilot: it would open a plain shell for
    /// `cli = "copilot"`, so the card is disabled instead.
    private(set) var copilotNeedsAgentUpdate = false
    private(set) var cursorAvailable: Bool?
    /// The probed agent predates Cursor: it would open a plain shell for
    /// `cli = "cursor"`, so the card is disabled instead.
    private(set) var cursorNeedsAgentUpdate = false
    private(set) var junieAvailable: Bool?
    /// The probed agent predates Junie: it would open a plain shell for
    /// `cli = "junie"`, so the card is disabled instead.
    private(set) var junieNeedsAgentUpdate = false
    private(set) var piAvailable: Bool?
    /// The probed agent predates Pi: it would open a plain shell for
    /// `cli = "pi"`, so the card is disabled instead.
    private(set) var piNeedsAgentUpdate = false
    private(set) var codexModels: [String] = codexModelsFallback
    private(set) var antigravityModels: [String] = antigravityModelsFallback
    /// Per-model Codex effort sets from `capabilities.cli.codex.model_details`;
    /// nil until an agent advertises them, so `codexEfforts(for:)` falls back
    /// to the static `reasoningEfforts` list.
    private(set) var codexModelDetails: [CliModelDetail]?
    /// Remaining `models_pending` re-probes. A budget rather than a one-shot:
    /// a legitimately slow agent-side warmup (each probe attempt may take 10s,
    /// and the old-CLI path takes two) can outlive several client probes, and
    /// a terminal pending answer would strand the visit on fallback lists with
    /// no reconciliation. Refilled by any non-pending answer; exhausted, it
    /// stops — a truly wedged warmup must not become an endless poll loop.
    private var warmupRetriesLeft = CreateSessionModel.warmupMaxRetries
    static let warmupMaxRetries = 8

    // Claude / Standard
    var claudeModel: String?
    var claudeEffort = "high"
    var claudeFastMode = false
    var claudeUltracode = false
    var claudeDebug = false
    var focusMode = true
    var claudeAppendSystemPrompt = ""
    var skipPermissions = false
    var noMemory = false
    /// Off by default: a Claude Code session opens in the chat view whenever
    /// the agent can run it.
    var terminalUI = false
    /// Claude Code's experimental Code Mode. The chat view sends it only when
    /// the agent's chat honours it (`claudeChatCodeMode`).
    var claudeCodeMode = false
    /// `capabilities.chat.claude`; nil until the probe answers, and chat is
    /// then assumed available (the agent decides).
    private(set) var chatCapability: ChatCapability?

    // Codex
    var codexModel: String?
    var codexSandbox = "workspace-write"
    var codexApproval = "on-request"
    var codexFullAuto = false
    /// Codex Auto review (`--approve-for-me`); applies only where the agent
    /// advertises it (`codexAutoReviewSupported`).
    var codexAutoReview = false
    /// `capabilities.cli.codex.auto_review`: an older agent drops the field.
    private(set) var codexAutoReviewSupported = false
    var codexReasoningEffort = "high"
    /// Off by default: a Codex session opens in the chat view whenever the
    /// agent can run it.
    var codexTerminalUI = false

    /// "Rich answers (beta)" (cards in a chat session) by agent kind; a kind
    /// without an entry is off.
    private var richAnswers: [String: Bool] = [:]
    /// The agent kinds with `capabilities.chat.<kind>.rich_answers`.
    private var richAnswersKinds: Set<String> = []
    /// The central server's switch (`capabilities.rich_answers`); off until it answers.
    private(set) var richAnswersAllowed = false

    /// The autonomy preset the sandbox / approval pair matches; nil for a
    /// hand-picked pair (Android `codexPreset`, web `codexPreset`).
    var codexPreset: CodexAutonomyPreset? {
        CodexAutonomyPreset.matching(
            sandbox: codexSandbox,
            approval: codexApproval,
            fullAuto: codexFullAuto,
            autoReview: codexAutoReviewOn
        )
    }

    /// Auto review is chosen and the agent advertises it.
    var codexAutoReviewOn: Bool { codexAutoReview && codexAutoReviewSupported && !codexFullAuto }

    func applyCodexPreset(_ preset: CodexAutonomyPreset) {
        codexSandbox = preset.sandbox
        codexApproval = preset.approval
        codexFullAuto = preset == .fullAccess
        codexAutoReview = preset == .autoReview
    }
    /// `capabilities.chat.codex`; nil until the probe answers.
    private(set) var codexChatCapability: ChatCapability?

    // Auto Scan — its own option bucket, deliberately not shared with the
    // Claude Code fields above so the two modes remember separate choices.
    var autoScanClaudeModel: String?
    var autoScanClaudeEffort = "high"
    var autoScanClaudeFastMode = false
    var autoScanClaudeUltracode = false
    var autoScanClaudeDebug = false
    var autoScanFocusMode = true
    var autoScanClaudeAppendSystemPrompt = ""
    var autoScanPlanMode = false
    /// Defaults ON: a scan runs unattended, so pausing at a permission prompt
    /// would strand it (Android `autoScanSkipPermissions = true`).
    var autoScanSkipPermissions = true
    var autoScanNoMemory = false
    var autoScanInitialPrompt = ""
    private(set) var autoScanStarting = false
    /// The agent's `detail` for a refused start (400), shown next to Start.
    private(set) var autoScanStartError: String?
    let autoScanSetup: AutoScanSetupModel
    /// A GitHub CLI install or sign-in terminal is being opened.
    private(set) var githubSetupStarting = false
    private(set) var activeScans: [AutoScanInstanceDto] = []
    /// Stored-workspace name the initial prompt was last seeded for, so
    /// re-entering the step keeps in-flight edits and only a workspace change
    /// re-seeds (Android `autoScanConfigInitializedFor`).
    private var autoScanPromptSeededFor: String?

    // Antigravity
    var antigravityModel: String?
    var antigravitySkipPermissions = false
    var antigravitySandbox = false
    var antigravityAddDirs = ""
    /// Off by default: an Antigravity session opens in the chat view whenever
    /// the agent can run it.
    var antigravityTerminalUI = false
    /// `capabilities.chat.antigravity`; nil until the probe answers.
    private(set) var antigravityChatCapability: ChatCapability?

    // OpenCode
    var opencodeAutoApprove = false
    /// OpenCode 2's Code Mode (MCP tools called from JavaScript); on in
    /// OpenCode by default.
    var opencodeCodeMode = true
    /// Off by default: an OpenCode session opens in the chat view whenever the
    /// agent can run it.
    var opencodeTerminalUI = false
    /// `capabilities.chat.opencode`; nil until the probe answers.
    private(set) var opencodeChatCapability: ChatCapability?

    // Copilot
    var copilotAllowAll = false
    /// Unlike Antigravity, Allow all and the sandbox combine: Copilot still
    /// asks before a command leaves the sandbox.
    var copilotSandbox = false
    /// `capabilities.cli.copilot.sandbox`: an older agent drops the field.
    private(set) var copilotSandboxSupported = false
    /// Copilot Fusion at this tier (`copilotFusionTiers`); nil is Off.
    var copilotFusionTier: String?
    /// `capabilities.cli.copilot.fusion_tier`: an older agent drops the field.
    private(set) var copilotFusionSupported = false
    /// Off by default: a Copilot session opens in the chat view whenever the
    /// agent can run it.
    var copilotTerminalUI = false
    /// `capabilities.chat.copilot`; nil until the probe answers.
    private(set) var copilotChatCapability: ChatCapability?

    // Cursor
    var cursorForce = false
    /// Off by default: a Cursor session opens in the chat view whenever the
    /// agent can run it.
    var cursorTerminalUI = false
    /// `capabilities.chat.cursor`; nil until the probe answers.
    private(set) var cursorChatCapability: ChatCapability?

    // Junie
    var juniePlanMode = false
    var junieBrave = false
    /// Off by default: a Junie session opens in the chat view whenever the
    /// agent can run it.
    var junieTerminalUI = false
    /// `capabilities.chat.junie`; nil until the probe answers.
    private(set) var junieChatCapability: ChatCapability?

    // Pi
    /// Off by default: a Pi session opens in the chat view whenever the
    /// agent can run it.
    var piTerminalUI = false
    /// Pi's codemode tool: the model writes JavaScript that calls the other tools.
    var piCodeMode = false
    /// `capabilities.chat.pi`; nil until the probe answers.
    private(set) var piChatCapability: ChatCapability?

    // Shared git options
    var worktree = false
    var branchName = ""

    /// `capabilities.git.worktree_base` from the mode-picker version probe.
    private(set) var worktreeBaseSupported = false
    private(set) var worktreeBases: WorktreeBasesState = .idle
    /// The chosen start point; nil means the agent's default. Not persisted:
    /// the agent keeps the workspace's last base (`last_used`) for every device.
    private(set) var baseBranch: String?
    /// Set once the user picks, so a later list load does not overwrite it.
    private var baseBranchPicked = false
    /// The picker's Refresh is running; the shown list stays until it answers.
    private(set) var worktreeBasesRefreshing = false
    /// The last Refresh did not answer; the previous list is still shown.
    private(set) var worktreeBasesRefreshFailed = false
    private var worktreeBasesLoadedFor: String?
    private var worktreeBasesGeneration = 0

    // Codex login
    private(set) var showCodexLogin = false
    /// A Codex "Continue a session" that hit `codex_auth_required`: retried
    /// after the sign-in instead of a new session.
    private var pendingCodexContinue: ChatStoredSession?
    var codexApiKey = ""

    private let agentAPI: AgentAPI
    private let sessionRepository: SessionRepository
    private let preferencesStore: PreferencesStore
    private let tokenStore: TokenStore
    private let customAgentTypesRepository: CustomAgentTypesRepository
    private let autoScanRepository: AutoScanRepository
    /// The agent's live workspace list (`projects.changed`), so an order saved
    /// on another device shows while the wizard is open. Optional so a model
    /// built without it keeps the one-shot `load()` snapshot.
    private let workspacesRepository: WorkspacesRepository?
    /// The central server's `/api/version`; without it rich answers are never offered.
    private let serverVersion: (@Sendable () async throws -> VersionInfoResponse)?
    private let navBroadcaster = Broadcaster<String>(replay: .none)
    /// Carries a workspace name to the Auto Scan monitor. Separate from
    /// `navBroadcaster` (which carries a session id) because the two lead to
    /// different routes. `.latestClearable` because the Workspaces-shortcut
    /// preset emits from inside `load()`, which can run before the screen's
    /// nav task subscribes — a non-replaying stream would drop it (the
    /// `SessionListModel` auto-resume pattern); the screen clears the cache
    /// once it has navigated.
    private let autoScanNavBroadcaster = Broadcaster<String>(replay: .latestClearable)
    /// Carries the session id of a GitHub CLI setup terminal. It opens on top
    /// of the wizard, which stays in the stack so its choices survive.
    private let setupNavBroadcaster = Broadcaster<String>(replay: .none)
    /// Stored workspace the wizard should open directly in Auto Scan config
    /// (the Workspaces screen shortcut); applied once `load()` resolves it.
    private let autoScanWorkspacePreset: String?
    private var didApplyAutoScanPreset = false
    /// Stored workspace the wizard opens on, at the mode step (the sessions
    /// drawer's "+" on a workspace); applied once `load()` lists it.
    private let initialWorkspace: String?
    private var didApplyInitialWorkspace = false

    /// Workspaces created inline via the New Session "Create new workspace…" flow,
    /// retained so a late initial `load()` (a still-pending `getWorkspaces`) cannot
    /// clobber the just-created selection — and its Git options — with a snapshot
    /// that predates the create.
    private var locallyCreatedWorkspaces: [WorkspaceInfo] = []

    init(
        agentAPI: AgentAPI,
        sessionRepository: SessionRepository,
        preferencesStore: PreferencesStore,
        tokenStore: TokenStore,
        customAgentTypesRepository: CustomAgentTypesRepository,
        autoScanRepository: AutoScanRepository,
        workspacesRepository: WorkspacesRepository? = nil,
        autoScanWorkspace: String? = nil,
        workspace: String? = nil,
        serverVersion: (@Sendable () async throws -> VersionInfoResponse)? = nil
    ) {
        self.agentAPI = agentAPI
        self.serverVersion = serverVersion
        self.sessionRepository = sessionRepository
        self.preferencesStore = preferencesStore
        self.tokenStore = tokenStore
        self.customAgentTypesRepository = customAgentTypesRepository
        self.autoScanRepository = autoScanRepository
        self.workspacesRepository = workspacesRepository
        self.autoScanWorkspacePreset = autoScanWorkspace
        self.initialWorkspace = workspace
        self.autoScanSetup = AutoScanSetupModel(agentAPI: agentAPI)
        self.autoScanTipsHidden = preferencesStore.isAutoScanTipsHidden()
        self.customTypes = customAgentTypesRepository.currentTypes
        self.typesAreLocal = customAgentTypesRepository.isAgentLocal
        self.accountHasCustomTypes = !customAgentTypesRepository.accountTypes.isEmpty
        self.modeOrder = customAgentTypesRepository.currentModeOrder
        self.activeScans = autoScanRepository.currentScans
        applyPrefill()
        autoScanSetup.applyClaudeOptions = { [weak self] in self?.applyAutoScanClaudeOptions($0) }
        autoScanSetup.applyInitialPrompt = { [weak self] in self?.autoScanInitialPrompt = $0 }
    }

    /// The Auto Scan tips were hidden; kept on the device for the next wizard.
    private(set) var autoScanTipsHidden = false

    func setAutoScanTipsHidden(_ hidden: Bool) {
        autoScanTipsHidden = hidden
        preferencesStore.setAutoScanTipsHidden(hidden)
    }

    func navEvents() -> AsyncStream<String> { navBroadcaster.subscribe(replayLatest: false) }

    func autoScanNavEvents() -> AsyncStream<String> { autoScanNavBroadcaster.subscribe() }

    func setupNavEvents() -> AsyncStream<String> { setupNavBroadcaster.subscribe(replayLatest: false) }

    /// Called by the screen once it has consumed the workspace name and
    /// navigated, so the cached id is not replayed.
    func clearAutoScanNav() { autoScanNavBroadcaster.clearReplay() }

    // MARK: - Availability

    var claudeEnabled: Bool { claudeAvailable != false }

    /// The agent is known not to run the chat view, so "Open sessions in"
    /// disables Chat and shows Terminal.
    var chatUnavailable: Bool { chatCapability.map { !$0.isAvailable } ?? false }

    /// The Claude Code session will open in the chat view.
    var claudeUsesChat: Bool { !terminalUI && !chatUnavailable }

    /// The agent's Claude chat honours Code Mode; an older agent refuses it there.
    var claudeChatCodeMode: Bool { chatCapability?.codeMode == true }

    var chatUnavailableReason: String? { Self.chatUnavailableReason(chatCapability) }

    var codexChatUnavailable: Bool { codexChatCapability.map { !$0.isAvailable } ?? false }

    /// The Codex session will open in the chat view.
    var codexUsesChat: Bool { !codexTerminalUI && !codexChatUnavailable }

    var codexChatUnavailableReason: String? { Self.chatUnavailableReason(codexChatCapability) }

    var antigravityChatUnavailable: Bool { antigravityChatCapability.map { !$0.isAvailable } ?? false }

    /// The Antigravity session will open in the chat view.
    var antigravityUsesChat: Bool { !antigravityTerminalUI && !antigravityChatUnavailable }

    var antigravityChatUnavailableReason: String? {
        Self.chatUnavailableReason(antigravityChatCapability, kind: "antigravity")
    }

    var opencodeChatUnavailable: Bool { opencodeChatCapability.map { !$0.isAvailable } ?? false }

    /// The OpenCode session will open in the chat view.
    var opencodeUsesChat: Bool { !opencodeTerminalUI && !opencodeChatUnavailable }

    var opencodeChatUnavailableReason: String? {
        Self.chatUnavailableReason(opencodeChatCapability, kind: "opencode")
    }

    var copilotChatUnavailable: Bool { copilotChatCapability.map { !$0.isAvailable } ?? false }

    /// The Copilot session will open in the chat view.
    var copilotUsesChat: Bool { !copilotTerminalUI && !copilotChatUnavailable }

    var copilotChatUnavailableReason: String? {
        Self.chatUnavailableReason(copilotChatCapability, kind: "copilot")
    }

    var cursorChatUnavailable: Bool { cursorChatCapability.map { !$0.isAvailable } ?? false }

    /// The Cursor session will open in the chat view.
    var cursorUsesChat: Bool { !cursorTerminalUI && !cursorChatUnavailable }

    var cursorChatUnavailableReason: String? {
        Self.chatUnavailableReason(cursorChatCapability, kind: "cursor")
    }

    var junieChatUnavailable: Bool { junieChatCapability.map { !$0.isAvailable } ?? false }

    /// The Junie session will open in the chat view.
    var junieUsesChat: Bool { !junieTerminalUI && !junieChatUnavailable }

    var junieChatUnavailableReason: String? {
        Self.chatUnavailableReason(junieChatCapability, kind: "junie")
    }

    var piChatUnavailable: Bool { piChatCapability.map { !$0.isAvailable } ?? false }

    /// The Pi session will open in the chat view.
    var piUsesChat: Bool { !piTerminalUI && !piChatUnavailable }

    var piChatUnavailableReason: String? {
        Self.chatUnavailableReason(piChatCapability, kind: "pi")
    }

    private func usesChat(_ mode: Mode) -> Bool {
        switch mode {
        case .standard: return claudeUsesChat
        case .codex: return codexUsesChat
        case .antigravity: return antigravityUsesChat
        case .opencode: return opencodeUsesChat
        case .copilot: return copilotUsesChat
        case .cursor: return cursorUsesChat
        case .junie: return junieUsesChat
        case .pi: return piUsesChat
        case .autoScan, .shell, .custom: return false
        }
    }

    /// "Rich answers (beta)" shows for a chat session when the central server
    /// and the agent both allow it. The agent kind itself is never checked, so
    /// an agent that gains the feature needs no app release.
    func offersRichAnswers(_ mode: Mode) -> Bool {
        guard let kind = mode.chatKind else { return false }
        return richAnswersAllowed && usesChat(mode) && richAnswersKinds.contains(kind)
    }

    func richAnswersOn(_ mode: Mode) -> Bool {
        mode.chatKind.flatMap { richAnswers[$0] } ?? false
    }

    func setRichAnswers(_ on: Bool, for mode: Mode) {
        guard let kind = mode.chatKind else { return }
        richAnswers[kind] = on
    }

    /// The request's `rich_answers`: `true` when the toggle shows and is on,
    /// else absent, because an older agent knows no such field.
    private func richAnswersField(_ mode: Mode) -> Bool? {
        offersRichAnswers(mode) && richAnswersOn(mode) ? true : nil
    }

    static func chatUnavailableReason(_ capability: ChatCapability?, kind: String = "claude") -> String? {
        switch capability {
        case .unsupportedAgent?: return "Update Mobaide on your PC to use the chat view."
        case .unavailable?:
            switch kind {
            case "antigravity":
                return "The chat view needs a newer Antigravity CLI on your PC: run agy update there."
            case "opencode": return "The chat view is not available for OpenCode on your PC."
            case "copilot": return "The chat view is not available for GitHub Copilot on your PC."
            case "cursor": return "The chat view is not available for Cursor on your PC."
            case "junie": return "The chat view is not available for Junie on your PC."
            case "pi": return "The chat view is not available for Pi on your PC."
            default: return "The chat view needs Node.js on your PC."
            }
        default: return nil
        }
    }

    /// The agent kind whose stored conversations "Continue a session" lists.
    var continueKind: String { mode?.chatKind ?? "claude" }

    private var continueCapability: ChatCapability? {
        switch mode {
        case .codex: return codexChatCapability
        case .antigravity: return antigravityChatCapability
        case .opencode: return opencodeChatCapability
        case .copilot: return copilotChatCapability
        case .cursor: return cursorChatCapability
        case .junie: return junieChatCapability
        case .pi: return piChatCapability
        default: return chatCapability
        }
    }

    /// Those conversations stay in sync with the agent's own apps on the PC.
    var continueIsLive: Bool { continueCapability?.isLive == true }

    /// "Continue a session" lists the agent's stored conversations.
    var canContinueSession: Bool {
        switch mode {
        case .standard: return claudeUsesChat && chatCapability?.canResume == true
        case .codex: return codexUsesChat && codexChatCapability?.canResume == true
        case .antigravity: return antigravityUsesChat && antigravityChatCapability?.canResume == true
        case .opencode: return opencodeUsesChat && opencodeChatCapability?.canResume == true
        case .copilot: return copilotUsesChat && copilotChatCapability?.canResume == true
        case .cursor: return cursorUsesChat && cursorChatCapability?.canResume == true
        case .junie: return junieUsesChat && junieChatCapability?.canResume == true
        case .pi: return piUsesChat && piChatCapability?.canResume == true
        default: return false
        }
    }

    /// The folder "This folder" lists: the selected workspace or the custom path.
    var continueFolder: String? {
        switch selection {
        case .stored: return selectedWorkspace?.path
        case .customPath(let path): return path.isEmpty ? nil : path
        case .none: return nil
        }
    }
    var codexEnabled: Bool { codexAvailable != false }
    var antigravityEnabled: Bool { antigravityAvailable != false }
    var opencodeEnabled: Bool { opencodeAvailable != false && !opencodeNeedsAgentUpdate }
    var copilotEnabled: Bool { copilotAvailable != false && !copilotNeedsAgentUpdate }
    var cursorEnabled: Bool { cursorAvailable != false && !cursorNeedsAgentUpdate }
    var junieEnabled: Bool { junieAvailable != false && !junieNeedsAgentUpdate }
    var piEnabled: Bool { piAvailable != false && !piNeedsAgentUpdate }

    /// Auto Scan needs a stored workspace. An agent without
    /// `capabilities.autoscan` scans Linear with Claude Code only, so it also
    /// needs a Linear API key on the workspace and the Claude CLI. A custom
    /// path or no selection can never satisfy it (Android `autoScanEnabled`).
    var autoScanEnabled: Bool {
        if autoScanSetup.isAvailable { return Self.storedName(selection) != nil }
        return claudeEnabled && selectedWorkspace?.has_linear_key == true
    }

    /// The scan already running for the selected stored workspace, if any. Auto
    /// Scan is one-per-workspace, so this turns a guaranteed 409 into a route to
    /// the live monitor.
    var runningScan: AutoScanInstanceDto? {
        guard case .stored(let name) = selection else { return nil }
        return activeScans.first { $0.workspace_name == name }
    }

    func isEnabled(_ mode: Mode) -> Bool {
        switch mode {
        case .standard: return claudeEnabled
        case .codex: return codexEnabled
        case .antigravity: return antigravityEnabled
        case .opencode: return opencodeEnabled
        case .copilot: return copilotEnabled
        case .cursor: return cursorEnabled
        case .junie: return junieEnabled
        case .pi: return piEnabled
        // A running scan keeps the card tappable even when the launch gate
        // would refuse — tapping opens its monitor rather than the config step.
        case .autoScan: return autoScanEnabled || runningScan != nil
        case .shell: return true
        // No CLI probe for custom types — the agent runs the command of its own
        // list, or the one the relay resolves; a launch failure surfaces from
        // the agent instead.
        case .custom: return true
        }
    }

    func reason(for mode: Mode) -> String {
        switch mode {
        case .standard:
            return claudeEnabled ? "Configure and launch a Claude session."
                : "Claude CLI is not installed on the agent."
        case .codex:
            return codexEnabled ? "Configure and launch an OpenAI Codex session."
                : "Codex CLI is not installed on the agent."
        case .antigravity:
            return antigravityEnabled ? "Configure and launch a Google Antigravity session."
                : "Antigravity CLI (agy) is not installed on the agent."
        case .opencode:
            if opencodeNeedsAgentUpdate { return "Update Mobaide on your PC to use OpenCode." }
            return opencodeEnabled ? "Configure and launch an OpenCode session."
                : "OpenCode CLI is not installed on the agent."
        case .copilot:
            if copilotNeedsAgentUpdate { return "Update Mobaide on your PC to use GitHub Copilot." }
            return copilotEnabled ? "Configure and launch a GitHub Copilot session."
                : "GitHub Copilot CLI is not installed on the agent."
        case .cursor:
            if cursorNeedsAgentUpdate { return "Update Mobaide on your PC to use Cursor." }
            return cursorEnabled ? "Configure and launch a Cursor session."
                : "Cursor CLI is not installed on the agent."
        case .junie:
            if junieNeedsAgentUpdate { return "Update Mobaide on your PC to use Junie." }
            return junieEnabled ? "Configure and launch a Junie session."
                : "Junie CLI is not installed on the agent."
        case .pi:
            if piNeedsAgentUpdate { return "Update Mobaide on your PC to use Pi." }
            return piEnabled ? "Configure and launch a Pi session."
                : "Pi is not installed on the agent."
        case .autoScan:
            if let running = runningScan {
                return "Already running for \(running.workspace_name) — tap to open the live monitor."
            }
            if autoScanSetup.isAvailable {
                return autoScanEnabled ? "Scan GitHub or Linear issues and launch agent sessions."
                    : "Auto Scan needs a saved workspace."
            }
            if !claudeEnabled {
                return "Auto Scan needs the Claude CLI, which isn't installed on the agent."
            }
            if !autoScanEnabled {
                return "Auto Scan needs a Linear API key for this workspace."
            }
            return "Scan Linear for matching issues and launch sessions."
        case .shell:
            return "Bash / cmd in the chosen directory"
        case .custom(let id):
            // The mode card renders the command itself (monospaced); this is
            // the config-step subtitle fallback.
            return customType(id: id)?.command ?? "Runs your saved launch command"
        }
    }

    func customType(id: String) -> CustomAgentTypeDto? {
        customTypes.first { $0.id == id }
    }

    /// Config-step section title (Android `TerminalConfig` TopAppBar parity):
    /// the custom type's live name, falling back to "Terminal session" when
    /// the type was deleted remotely mid-wizard.
    func modeTitle(_ mode: Mode) -> String {
        switch mode {
        case .standard: return "Claude Code"
        case .codex: return "Codex"
        case .antigravity: return "Antigravity"
        case .opencode: return "OpenCode"
        case .copilot: return "GitHub Copilot"
        case .cursor: return "Cursor"
        case .junie: return "Junie"
        case .pi: return "Pi"
        case .autoScan: return "Auto Scan"
        case .shell: return "Terminal"
        case .custom(let id): return customType(id: id)?.name ?? "Terminal session"
        }
    }

    func claudeEfforts(for model: String?) -> [String] {
        (model == "opus" || model == "fable" || model == "sonnet")
            ? ["low", "medium", "high", "xhigh", "max"]
            : ["low", "medium", "high"]
    }

    /// The Codex model picker's options, with the keep-selected repair: a
    /// restored model absent from the advertised/fallback list (e.g. a
    /// pre-refresh `gpt-5.3-codex-spark` from persisted prefs) must stay in
    /// the options, or the SwiftUI Picker — which renders selection by tag —
    /// shows no selection while `buildRequest()` still submits the hidden
    /// value. Mirrors the effort picker's append and web's `modelOptions`.
    var codexModelOptions: [String] { codexModelOptions(selected: codexModel) }

    func codexModelOptions(selected: String?) -> [String] {
        guard let selected, !codexModels.contains(selected) else { return codexModels }
        return codexModels + [selected]
    }

    /// The effort options for a Codex model: the agent-advertised per-model set
    /// when `model_details` knows it, else the static `reasoningEfforts`
    /// fallback. The Default (nil) model always takes the fallback — which
    /// model the agent resolves it to is unknown here (`claudeEfforts(for:)`'s
    /// nil posture).
    func codexEfforts(for model: String?) -> [String] {
        guard let model,
              let detail = codexModelDetails?.first(where: { $0.id == model })
        else { return CreateSessionModel.reasoningEfforts }
        return detail.efforts
    }

    /// Model switches route through here (not a bare assignment) so a stranded
    /// effort re-defaults: when the new model's advertised set lacks the current
    /// effort, take the catalog default, else `high` when advertised, else the
    /// set's first entry. A model without a catalog entry (or the nil Default
    /// model) keeps the effort — its capabilities are unknown, never downshift
    /// on a guess. Unlike Claude there is deliberately NO submit-time clamp:
    /// combined with the picker's keep-selected repair it would silently send a
    /// different effort than the field displays.
    func setCodexModel(_ model: String?) {
        codexModel = model
        codexReasoningEffort = codexEffort(afterSwitchingTo: model, from: codexReasoningEffort)
    }

    /// `setCodexModel` for Auto Scan's own Codex options.
    func setAutoScanCodexModel(_ model: String?) {
        autoScanSetup.codexOptions.model = model
        // "Agent default" fits every model.
        if let effort = autoScanSetup.codexOptions.reasoning_effort {
            autoScanSetup.codexOptions.reasoning_effort = codexEffort(afterSwitchingTo: model, from: effort)
        }
    }

    private func codexEffort(afterSwitchingTo model: String?, from effort: String) -> String {
        guard let model,
              let detail = codexModelDetails?.first(where: { $0.id == model }),
              !detail.efforts.contains(effort)
        else { return effort }
        return detail.defaultEffort
            ?? (detail.efforts.contains("high") ? "high" : detail.efforts[0])
    }

    var effectiveClaudeModel: String? { claudeFastMode ? "opus" : claudeModel }

    /// The user-selected effort, clamped to the set valid for the effective model,
    /// so switching to haiku (the only capped model, offering just `low`/`medium`/
    /// `high`) never submits an unsupported effort. `high` is valid for every model.
    /// Ultracode leaves the effort unchanged, as Claude Code's `/effort` toggle does.
    var effectiveClaudeEffort: String {
        claudeEfforts(for: effectiveClaudeModel).contains(claudeEffort) ? claudeEffort : "high"
    }

    /// Same fast-mode and effort rules as the Claude Code bucket, applied to
    /// Auto Scan's own selections.
    var effectiveAutoScanModel: String? { autoScanClaudeFastMode ? "opus" : autoScanClaudeModel }

    var effectiveAutoScanEffort: String {
        claudeEfforts(for: effectiveAutoScanModel).contains(autoScanClaudeEffort)
            ? autoScanClaudeEffort : "high"
    }

    // MARK: - Loading

    func load() async {
        do {
            var fetched = try await agentAPI.getWorkspaces()
            // A create can land while this initial fetch is still in flight;
            // re-add any inline-created workspace the snapshot predates so it is
            // not dropped (the fetched entry wins when both are present).
            for created in locallyCreatedWorkspaces where !fetched.contains(where: { $0.name == created.name }) {
                fetched.append(created)
            }
            self.workspaces = fetched
            applyInitialWorkspace()
            applyWorkspacePrefill()
            if autoScanWorkspacePreset != nil {
                // The preset chooses between the config step and the live
                // monitor from `runningScan`, and it applies exactly once — so
                // the scan list has to be warm *before* it runs. `init` seeds
                // it from a repository cache that is empty on a cold start, and
                // the sibling `observeScans()` task refreshes concurrently with
                // no ordering guarantee. Without this the shortcut lands in the
                // config step for an already-scanning workspace, recoverable only
                // by a start that 409s — and not even that when the Claude CLI
                // is missing, since the Start button is then disabled.
                activeScans = await autoScanRepository.refresh().scans
                // The preset skips the mode picker, where the probe normally
                // runs: the config step needs the CLI list, and the preset
                // needs `capabilities.autoscan` to accept a workspace without
                // a Linear key.
                await refreshCliAvailability()
            }
            applyAutoScanPreset()
        } catch {
            // Non-fatal: the wizard still allows a custom path. The repository's
            // cached list is not a fallback — it is not scoped to this account
            // or agent.
        }
    }

    /// Seeds the scan list from REST (autoscan may be unconfigured — swallowed
    /// by `refresh`), then mirrors bus-driven updates so the mode card can
    /// report a scan started from another device mid-wizard.
    func observeScans() async {
        _ = await autoScanRepository.refresh()
        for await scans in autoScanRepository.scans() {
            activeScans = scans
            // Every list push carries the agent-wide default prompt, so a seed
            // that found none is tried again here. Only on the step itself:
            // before it the version probe may not have answered, and the seed
            // would latch Linear's default.
            if step == .config, mode == .autoScan, autoScanInitialPrompt.isEmpty { seedAutoScanPrompt() }
        }
    }

    /// Workspaces-screen shortcut: drop straight into the Auto Scan config step
    /// for `autoScanWorkspacePreset`. Runs once, after `load()` has the workspace
    /// (on an agent without `capabilities.autoscan` its `has_linear_key` is the
    /// launch gate). An already-running scan routes to the monitor instead; a
    /// workspace that lost its Linear key falls back to the mode picker rather
    /// than a dead end.
    private func applyAutoScanPreset() {
        guard !didApplyAutoScanPreset, let name = autoScanWorkspacePreset else { return }
        guard workspaces.contains(where: { $0.name == name }) else { return }
        didApplyAutoScanPreset = true
        selection = .stored(name)
        if let running = runningScan {
            autoScanNavBroadcaster.emit(running.workspace_name)
            return
        }
        guard let workspace = selectedWorkspace,
              workspace.has_linear_key || autoScanSetup.isAvailable
        else {
            step = .modePick
            return
        }
        seedAutoScanPrompt()
        autoScanSetup.prepare(for: workspace)
        mode = .autoScan
        step = .config
    }

    private func serverRichAnswersAllowed() async -> Bool {
        guard let serverVersion, let version = try? await serverVersion() else { return false }
        return version.richAnswersAllowed
    }

    func refreshCliAvailability() async {
        async let serverAllowsRichAnswers = serverRichAnswersAllowed()
        guard let version = try? await agentAPI.getAgentVersion() else {
            autoScanSetup.applyProbe(nil)
            return
        }
        richAnswersKinds = Set(Mode.builtIn.compactMap(\.chatKind).filter(version.chatRichAnswers))
        autoScanSetup.applyProbe(version)
        Task { [weak self, customAgentTypesRepository] in
            await customAgentTypesRepository.applyAgentCapability(version)
            self?.typesAreLocal = customAgentTypesRepository.isAgentLocal
            self?.accountHasCustomTypes = !customAgentTypesRepository.accountTypes.isEmpty
        }
        worktreeBaseSupported = version.gitCapability("worktree_base")
        claudeAvailable = version.cliAvailable("claude")
        chatCapability = version.chatCapability("claude")
        codexChatCapability = version.chatCapability("codex")
        antigravityChatCapability = version.chatCapability("antigravity")
        opencodeChatCapability = version.chatCapability("opencode")
        copilotChatCapability = version.chatCapability("copilot")
        cursorChatCapability = version.chatCapability("cursor")
        junieChatCapability = version.chatCapability("junie")
        piChatCapability = version.chatCapability("pi")
        codexAvailable = version.cliAvailable("codex")
        codexAutoReviewSupported = version.cliFeature("codex", "auto_review")
        antigravityAvailable = version.cliAvailable("antigravity")
        opencodeAvailable = version.cliAvailable("opencode")
        opencodeNeedsAgentUpdate = !version.cliKnown("opencode")
        copilotAvailable = version.cliAvailable("copilot")
        copilotNeedsAgentUpdate = !version.cliKnown("copilot")
        copilotSandboxSupported = version.cliFeature("copilot", "sandbox")
        copilotFusionSupported = version.cliFeature("copilot", "fusion_tier")
        cursorAvailable = version.cliAvailable("cursor")
        cursorNeedsAgentUpdate = !version.cliKnown("cursor")
        junieAvailable = version.cliAvailable("junie")
        junieNeedsAgentUpdate = !version.cliKnown("junie")
        piAvailable = version.cliAvailable("pi")
        piNeedsAgentUpdate = !version.cliKnown("pi")
        if let models = version.cliModels("codex"), !models.isEmpty { codexModels = models }
        if let models = version.cliModels("antigravity"), !models.isEmpty { antigravityModels = models }
        // Overwritten, never keep-last-known (unlike the model lists above): a
        // stale catalog retained from a previous probe — the agent restarted
        // on an older build, say — would keep offering efforts the current
        // agent may reject.
        let details = version.cliModelDetails("codex")
        codexModelDetails = details
        richAnswersAllowed = await serverAllowsRichAnswers
        // models_pending: the agent's startup enumeration was still warming
        // when it answered, so absent details are provisional — no reconcile
        // (the marker itself proves a catalog-era agent, so a persisted
        // catalog effort is safe to keep), and delayed re-probes continue
        // until the warmed answer arrives, bounded by `warmupRetriesLeft`.
        if version.cliModelsPending("codex") {
            if warmupRetriesLeft > 0 {
                warmupRetriesLeft -= 1
                Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 2_500_000_000)
                    await self?.refreshCliAvailability()
                }
            }
            return
        }
        warmupRetriesLeft = CreateSessionModel.warmupMaxRetries
        codexReasoningEffort = reconciledCodexEffort(
            model: codexModel, effort: codexReasoningEffort, details: details
        )
    }

    /// The reasoning effort actually submittable to the probed agent. No
    /// `model_details` advertised → possibly a pre-catalog agent whose wire
    /// schema still 422s efforts outside the static vocabulary, so anything
    /// outside it drops to the default. Details advertised and the selected
    /// model's entry omits the effort → the catalog says the model cannot
    /// serve it, so the same re-default `setCodexModel` applies on a switch
    /// runs here. A model without a catalog entry (or the nil Default model)
    /// keeps the effort — its capabilities are unknown, never downshift on a
    /// guess.
    private func reconciledCodexEffort(
        model: String?, effort: String, details: [CliModelDetail]?
    ) -> String {
        guard let details else {
            return CreateSessionModel.reasoningEfforts.contains(effort) ? effort : "high"
        }
        guard let model,
              let detail = details.first(where: { $0.id == model }),
              !detail.efforts.contains(effort)
        else { return effort }
        return detail.defaultEffort
            ?? (detail.efforts.contains("high") ? "high" : detail.efforts[0])
    }

    /// Mirrors the repository's push-driven cache into the wizard. The loop
    /// only reassigns `customTypes` — a selected `.custom` mode is deliberately
    /// kept when its type disappears (see `Mode.custom`).
    func observeCustomTypes() async {
        for await types in customAgentTypesRepository.types() {
            customTypes = types
            typesAreLocal = customAgentTypesRepository.isAgentLocal
            accountHasCustomTypes = !customAgentTypesRepository.accountTypes.isEmpty
        }
    }

    /// Best-effort cold-start seed (the bus reconcile owns steady-state): the
    /// list of a computer that keeps its own, else the account list.
    func refreshCustomTypes() async {
        if customAgentTypesRepository.isAgentLocal {
            try? await customAgentTypesRepository.refreshAgentTypes()
        } else {
            try? await customAgentTypesRepository.refreshCustomTypes()
        }
        typesAreLocal = customAgentTypesRepository.isAgentLocal
        accountHasCustomTypes = !customAgentTypesRepository.accountTypes.isEmpty
    }

    // MARK: - Reorder

    func observeModeOrder() async {
        for await order in customAgentTypesRepository.modeOrder() {
            modeOrder = order
        }
    }

    /// Best-effort cold-start seed of the mode order.
    func refreshModeOrder() async {
        try? await customAgentTypesRepository.refreshModeOrder()
    }

    /// The mode-picker cards, built-in and custom, in the account's order.
    var orderedModes: [Mode] {
        Self.orderModes(Mode.builtIn + customTypes.map { .custom($0.id) }, by: modeOrder)
    }

    /// Put `modes` in the saved `order`. A mode the order names is ranked by
    /// its place there; a mode it does not name (a custom type created after
    /// the last reorder, a mode a newer client added) keeps its default place
    /// among the other unnamed modes, after the named ones. Same rule on
    /// Android and web.
    static func orderModes(_ modes: [Mode], by order: [String]) -> [Mode] {
        guard !order.isEmpty else { return modes }
        var rank: [String: Int] = [:]
        for (index, id) in order.enumerated() where rank[id] == nil {
            rank[id] = index
        }
        return modes.enumerated()
            .map { (key: rank[$0.element.orderId] ?? order.count + $0.offset, mode: $0.element) }
            .sorted { $0.key < $1.key }
            .map(\.mode)
    }

    /// Save the account's mode order after a drag; the repository shows the
    /// new order at once and reverts it if the save fails.
    func moveModes(fromOffsets source: IndexSet, toOffset destination: Int) {
        var ids = orderedModes.map(\.orderId)
        let before = ids
        ids.move(fromOffsets: source, toOffset: destination)
        guard ids != before else { return }
        Task { [weak self, customAgentTypesRepository] in
            do {
                try await customAgentTypesRepository.saveModeOrder(ids)
            } catch {
                self?.error = "Reorder failed — reverted."
            }
        }
    }

    /// Save the agent's workspace order after a drag (every client shows it).
    /// Saves run one at a time, in the order the user made them.
    func moveWorkspaces(fromOffsets source: IndexSet, toOffset destination: Int) {
        let before = workspaces.map(\.name)
        workspaces.move(fromOffsets: source, toOffset: destination)
        let names = workspaces.map(\.name)
        guard names != before else { return }
        pendingWorkspaceOrder = names
        let previous = workspaceOrderSaveTail
        let agentAPI = self.agentAPI
        let save = Task { @MainActor [weak self] in
            await previous?.value
            do {
                let saved = try await agentAPI.reorderWorkspaces(WorkspaceOrderRequest(names: names))
                self?.workspaceOrderSaved(names, saved)
            } catch {
                self?.workspaceOrderFailed(names)
            }
        }
        workspaceOrderSaveTail = Task { await save.value }
    }

    private func workspaceOrderSaved(_ names: [String], _ saved: [WorkspaceInfo]) {
        // Take the confirmed `order` values even while a newer drop is
        // pending, so a later failure reverts to what the agent holds.
        let confirmed = Dictionary(saved.map { ($0.name, $0) }, uniquingKeysWith: { first, _ in first })
        workspaces = workspaces.map { confirmed[$0.name] ?? $0 }
        guard pendingWorkspaceOrder == names else { return }
        pendingWorkspaceOrder = nil
        applyServerWorkspaces(saved)
    }

    /// Mirrors the repository's push-driven list into the wizard. The value the
    /// stream replays on subscribe is skipped: it can predate this agent (the
    /// repository is not purged on sign-out), and `load()` fetches the list
    /// itself. Every push after it is applied. The repository seeds its stream
    /// with `[]`, so the first element is always that replay.
    func observeWorkspaces() async {
        guard let workspacesRepository else { return }
        var isReplay = true
        for await list in workspacesRepository.workspaces() {
            defer { isReplay = false }
            if isReplay { continue }
            applyServerWorkspaces(list)
        }
    }

    /// Show a server list: workspaces created inline are kept, and a drop whose
    /// save is still in flight keeps its order until the server matches it.
    private func applyServerWorkspaces(_ list: [WorkspaceInfo]) {
        var merged = list
        for created in locallyCreatedWorkspaces where !merged.contains(where: { $0.name == created.name }) {
            merged.append(created)
        }
        merged.sort { $0.order < $1.order }
        if let pending = pendingWorkspaceOrder {
            if merged.map(\.name) == pending {
                pendingWorkspaceOrder = nil
            } else {
                let rank = Dictionary(pending.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
                merged.sort { (rank[$0.name] ?? Int.max) < (rank[$1.name] ?? Int.max) }
            }
        }
        workspaces = merged
    }

    /// A local move never touches `order`, so sorting by it restores the
    /// server's order.
    private func workspaceOrderFailed(_ names: [String]) {
        guard pendingWorkspaceOrder == names else { return }
        pendingWorkspaceOrder = nil
        workspaces.sort { $0.order < $1.order }
        error = "Reorder failed — reverted."
    }

    // MARK: - Worktree base branch

    /// The Base branch row shows for a session-creating mode, a stored git
    /// workspace with the worktree on, and an agent that supports it.
    var showsBaseBranchPicker: Bool {
        guard worktreeBaseSupported, showsGitOptions, worktree else { return false }
        return mode != .autoScan
    }

    /// The `.task(id:)` key that loads the list: the workspace name while the
    /// row is visible, else nil.
    var worktreeBasesLoadKey: String? {
        showsBaseBranchPicker ? Self.storedName(selection) : nil
    }

    /// Fetches the list once per workspace; `force` retries after a failure.
    /// A reply for a workspace that is no longer selected is dropped.
    func loadWorktreeBases(force: Bool = false) async {
        guard showsBaseBranchPicker, let name = Self.storedName(selection) else { return }
        if !force, worktreeBasesLoadedFor == name { return }
        worktreeBasesLoadedFor = name
        worktreeBasesGeneration += 1
        let generation = worktreeBasesGeneration
        worktreeBases = .loading
        worktreeBasesRefreshing = false
        worktreeBasesRefreshFailed = false
        do {
            let response = try await agentAPI.getWorktreeBases(workspaceName: name)
            guard generation == worktreeBasesGeneration else { return }
            worktreeBases = .loaded(response)
            if !baseBranchPicked { baseBranch = response.preselected }
        } catch {
            guard generation == worktreeBasesGeneration else { return }
            if Task.isCancelled {
                // The row left the screen mid-load; load again when it returns.
                worktreeBasesLoadedFor = nil
                worktreeBases = .idle
            } else {
                worktreeBases = .failed
            }
        }
    }

    /// The picker's Refresh: the agent fetches the remotes even if it fetched
    /// moments ago. A pick the new list no longer has falls back to the preselection.
    func refreshWorktreeBases() async {
        guard showsBaseBranchPicker, let name = Self.storedName(selection),
              case .loaded = worktreeBases, !worktreeBasesRefreshing else { return }
        worktreeBasesGeneration += 1
        let generation = worktreeBasesGeneration
        worktreeBasesRefreshing = true
        worktreeBasesRefreshFailed = false
        do {
            let response = try await agentAPI.getWorktreeBases(workspaceName: name, refresh: true)
            guard generation == worktreeBasesGeneration else { return }
            worktreeBasesRefreshing = false
            worktreeBases = .loaded(response)
            let pickKept = baseBranchPicked
                && (baseBranch == nil || response.refs.contains { $0.ref == baseBranch })
            if !pickKept {
                baseBranch = response.preselected
                baseBranchPicked = false
            }
        } catch {
            guard generation == worktreeBasesGeneration else { return }
            worktreeBasesRefreshing = false
            worktreeBasesRefreshFailed = true
        }
    }

    /// Why the picker's list may be out of date, or nil when it is current.
    var worktreeBasesNotice: String? {
        guard case .loaded(let bases) = worktreeBases else { return nil }
        if worktreeBasesRefreshFailed { return "Couldn't refresh branches. Showing the previous list." }
        if bases.fetch_failed { return "Couldn't fetch all remotes. Remote branches may be out of date." }
        return nil
    }

    func pickBaseBranch(_ ref: String?) {
        baseBranch = ref
        baseBranchPicked = true
    }

    /// The base the request carries: only from a loaded list, so a failed
    /// load creates from the agent's default.
    var effectiveBaseBranch: String? {
        guard showsBaseBranchPicker, case .loaded = worktreeBases else { return nil }
        return baseBranch
    }

    private func resetWorktreeBases() {
        worktreeBasesGeneration += 1
        worktreeBasesLoadedFor = nil
        worktreeBases = .idle
        worktreeBasesRefreshing = false
        worktreeBasesRefreshFailed = false
        baseBranch = nil
        baseBranchPicked = false
    }

    private static func storedName(_ selection: WorkspaceSelection) -> String? {
        if case .stored(let name) = selection { return name }
        return nil
    }

    // MARK: - Navigation between steps

    /// Gates the Continue button, which only a hand-typed directory needs:
    /// every other pick on the workspace step moves on by itself.
    var canContinueWorkspace: Bool {
        guard case .customPath = selection else { return false }
        return !customPathDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && customPathError == nil
    }

    /// Picks a stored workspace and moves on to the mode step in the same tap.
    func selectStoredWorkspace(_ name: String) {
        selection = .stored(name)
        customPathError = nil
        step = .modePick
    }

    /// Called after `WorkspaceFormSheet` reports a successful create (New Session
    /// inline "Create new workspace…"). Mirrors Android `onWorkspaceCreated`: selects
    /// the returned workspace and gates worktree/branch off its own `is_git`. The
    /// workspace is merged into this wizard's `workspaces` at once, so
    /// `selectedWorkspace`/`showsGitOptions` resolve before the `projects.changed`
    /// echo reaches `observeWorkspaces()`. A save made from the workspace step
    /// counts as picking the new workspace, so the wizard moves on.
    func onWorkspaceCreated(_ workspace: WorkspaceInfo) {
        Self.upsert(workspace, into: &workspaces)
        Self.upsert(workspace, into: &locallyCreatedWorkspaces)
        selection = .stored(workspace.name)
        customPathDraft = ""
        customPathError = nil
        if !workspace.is_git {
            worktree = false
            branchName = ""
        }
        if step == .workspaceSelect { step = .modePick }
    }

    private static func upsert(_ workspace: WorkspaceInfo, into list: inout [WorkspaceInfo]) {
        if let index = list.firstIndex(where: { $0.name == workspace.name }) {
            list[index] = workspace
        } else {
            list.append(workspace)
        }
    }

    /// Enters "Custom path…" mode and loads the per-agent recents. Re-selecting
    /// while already in the mode only refreshes them: the row stays on screen
    /// (as on Android), so a stray second tap must not wipe a draft the user
    /// has already typed.
    func selectCustomPath() {
        if case .customPath = selection {
            refreshRecentCustomPaths()
            return
        }
        selection = .customPath("")
        customPathDraft = ""
        customPathError = nil
        worktree = false
        branchName = ""
        refreshRecentCustomPaths()
    }

    /// Fills the field from a recent and moves on, after the same validation
    /// as typed text (Android `pickRecentCustomPath`). A recent that no longer
    /// validates stays in the field under its error.
    func pickRecentCustomPath(_ path: String) {
        setCustomPath(path)
        continueFromWorkspace()
    }

    func removeRecentCustomPath(_ path: String) {
        guard let agentKey = agentScopeKey else { return }
        preferencesStore.removeRecentCustomPath(agentKey: agentKey, path: path)
        refreshRecentCustomPaths()
    }

    private func refreshRecentCustomPaths() {
        guard let agentKey = agentScopeKey else {
            recentCustomPaths = []
            return
        }
        recentCustomPaths = preferencesStore.getRecentCustomPaths(agentKey: agentKey)
    }

    private var agentScopeKey: String? {
        tokenStore.getAgentScopeKey()
    }

    func setCustomPath(_ path: String) {
        customPathDraft = path
        customPathError = Self.validateCustomPath(path)
        // Store the trimmed path (sent verbatim as `cwd`); the draft keeps the
        // raw text for the field. Whitespace validates but would create the
        // session in the wrong directory, and the trailing separator a picked
        // folder suggestion leaves would duplicate a recent.
        selection = .customPath(
            PathCompletion.trimTrailingSeparator(path.trimmingCharacters(in: .whitespacesAndNewlines))
        )
    }

    func continueFromWorkspace() {
        if case .customPath = selection {
            customPathError = Self.validateCustomPath(customPathDraft)
            guard customPathError == nil else { return }
        }
        step = .modePick
    }

    func selectMode(_ mode: Mode) {
        guard isEnabled(mode) else { return }
        if mode == .autoScan {
            // One scan per workspace: an existing one is opened, not reconfigured.
            if let running = runningScan {
                autoScanNavBroadcaster.emit(running.workspace_name)
                return
            }
            seedAutoScanPrompt()
            if let workspace = selectedWorkspace { autoScanSetup.prepare(for: workspace) }
        }
        self.mode = mode
        step = .config
    }

    /// Per-workspace saved prompt → the agent-wide default (Android
    /// `selectAutoScanMode`). Re-seeds only when the selected workspace changed,
    /// so returning to the step does not discard the user's edits.
    ///
    /// Latches `autoScanPromptSeededFor` only once a source actually resolved.
    /// The agent-wide default rides in on the scan-list refresh, so reaching
    /// this step before that lands would otherwise mark the workspace seeded with
    /// an empty prompt and strand it that way for the rest of the wizard's
    /// life — `observeScans()` re-attempts the seed once the refresh returns.
    ///
    /// The agent-wide default is Linear's. An agent with
    /// `capabilities.autoscan` uses the chosen source's default for an empty
    /// prompt, so there only the saved prompt seeds, and an empty field latches.
    private func seedAutoScanPrompt() {
        guard case .stored(let name) = selection, autoScanPromptSeededFor != name else { return }
        let saved = workspaces.first(where: { $0.name == name })?.auto_scan_prompt
        if autoScanSetup.isAvailable {
            autoScanPromptSeededFor = name
            autoScanInitialPrompt = saved ?? ""
            return
        }
        guard let prompt = saved ?? autoScanRepository.autoScanPrompt else { return }
        autoScanPromptSeededFor = name
        autoScanInitialPrompt = prompt
    }

    func back() {
        switch step {
        case .config: step = .modePick
        case .modePick: step = .workspaceSelect
        case .workspaceSelect: break
        }
    }

    // Antigravity: skip_permissions and sandbox are mutually exclusive.
    func setAntigravitySkipPermissions(_ on: Bool) {
        antigravitySkipPermissions = on
        if on { antigravitySandbox = false }
    }

    func setAntigravitySandbox(_ on: Bool) {
        antigravitySandbox = on
        if on { antigravitySkipPermissions = false }
    }

    // MARK: - Submit

    var canCreate: Bool {
        selection != .none && !submitting
    }

    func create() async {
        guard let mode, canCreate else { return }
        // Auto Scan has its own submit button and endpoint; it never reaches
        // the create-session path.
        guard let request = buildRequest(mode: mode) else { return }
        await launch(request, mode: mode, savesLaunchPrefs: true)
    }

    /// Opens a terminal session that runs OpenCode's own provider sign-in.
    func connectOpenCodeProvider() async {
        guard mode == .opencode, canCreate, let request = connectRequest() else { return }
        // A sign-in is not a launch of the agent: its options are not remembered.
        await launch(request, mode: .opencode, savesLaunchPrefs: false)
    }

    private func launch(_ request: CreateSessionRequest, mode: Mode, savesLaunchPrefs: Bool) async {
        // Both halves of the recents write are pinned before the round-trip: the
        // wizard stays interactive while the POST is in flight, so re-reading
        // afterwards could file a directory that was never launched — or file it
        // under whichever agent the user switched to meanwhile.
        let launchSelection = selection
        let launchScopeKey = agentScopeKey
        submitting = true
        error = nil
        do {
            let response = try await sessionRepository.createSession(request)
            persistLastUsed(
                selection: launchSelection,
                scopeKey: launchScopeKey,
                mode: mode,
                savesLaunchPrefs: savesLaunchPrefs,
                response: response
            )
            submitting = false
            navBroadcaster.emit(response.session_id)
        } catch let apiError as APIError where mode == .codex && apiError.errorBody.contains("codex_auth_required") {
            submitting = false
            showCodexLogin = true
        } catch let apiError as APIError where Self.chatUnavailableDetail(apiError.errorBody) != nil {
            submitting = false
            self.error = Self.chatUnavailableMessage(Self.chatUnavailableDetail(apiError.errorBody))
        } catch let apiError as APIError where Self.isAgentUpdateRequired(apiError.errorBody) {
            // Relay-side gate: the agent's live tunnel negotiated a protocol
            // too old to launch custom agent types.
            submitting = false
            self.error = "Update your agent to launch custom agent types"
        } catch let apiError as APIError where apiError.code == 400 && mode.isCustom
            && ConflictDetail.stringOrNil(from: apiError.errorBody) == Self.relayOnlyCustomTypeDetail
            && launchScopeKey.map({ agentAPI.secure?.route(agentId: $0) == .channel }) == true {
            // On the secure channel the relay cannot add the launch command of
            // a custom type. An agent without its own list answers with this
            // exact detail; it starts the type after an update. The detail,
            // not the probed list, decides, so the answer is right also before
            // the probe. Any other reason shows in the generic text.
            submitting = false
            self.error = Self.customTypeNeedsAgentUpdateMessage
        } catch let apiError as APIError where apiError.code == 404 && mode.isCustom
            && ConflictDetail.string(from: apiError.errorBody) == "Custom agent type not found" {
            // The type was deleted between rendering the card and the launch —
            // refresh so the stale card disappears. Keyed on the relay's exact
            // detail string, not the status alone: a 404 from a concurrently
            // deleted workspace must fall through to the generic message.
            submitting = false
            self.error = "This agent type was deleted"
            await refreshCustomTypes()
        } catch {
            submitting = false
            self.error = "Failed to create session: \(Self.failureReason(error))"
        }
    }

    /// The agent's own reason, not the raw HTTP body.
    private static func failureReason(_ error: any Error) -> String {
        (error as? APIError).flatMap { ConflictDetail.stringOrNil(from: $0.errorBody) } ?? String(describing: error)
    }

    /// The relay's proto-gate 409 carries a top-level marker (unlike the codex
    /// marker, which is matched anywhere in the body).
    static func isAgentUpdateRequired(_ errorBody: String) -> Bool {
        guard
            let data = errorBody.data(using: .utf8),
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return false }
        return object["agent_update_required"] as? Bool == true
    }

    static let customTypeNeedsAgentUpdateMessage = "Update Mobaide on this computer to start custom agent types."
    /// The `detail` of an agent from before custom agent types on the agent, for a custom kind.
    static let relayOnlyCustomTypeDetail = "Custom agent types can only be launched through the relay"

    func submitCodexLogin() async {
        let key = codexApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { return }
        let pending = pendingCodexContinue
        pendingCodexContinue = nil
        showCodexLogin = false
        codexApiKey = ""
        do {
            _ = try await agentAPI.codexLogin(apiKey: key)
            if let pending {
                await continueSession(pending)
            } else {
                await create()
            }
        } catch {
            self.error = "Codex login failed: \(String(describing: error))"
        }
    }

    func cancelCodexLogin() {
        showCodexLogin = false
        codexApiKey = ""
        pendingCodexContinue = nil
    }

    func hideCodexLogin() {
        showCodexLogin = false
    }

    // MARK: - Custom agent type editor / delete

    // Server-enforced limits on custom agent types (post-trim); validated
    // client-side too so the editor errors without a round trip.
    static let maxTypeNameLength = 60
    static let maxTypeCommandLength = 1000

    /// Android-parity validation on trimmed values; nil means valid. Lengths
    /// are counted in Unicode scalars to match the server's limits (Pydantic
    /// `max_length` counts code points) — Swift's `count` counts grapheme
    /// clusters and would falsely accept supplementary-plane input (emoji,
    /// rare CJK) the server rejects.
    static func validateCustomType(name: String, command: String) -> String? {
        if name.isEmpty { return "Name is required" }
        if name.unicodeScalars.count > maxTypeNameLength {
            return "Name must be at most \(maxTypeNameLength) characters"
        }
        if command.isEmpty { return "Command is required" }
        if command.unicodeScalars.count > maxTypeCommandLength {
            return "Command must be at most \(maxTypeCommandLength) characters"
        }
        return nil
    }

    /// Undo iOS smart punctuation in a launch command: curly quotes back to
    /// ASCII quotes, em-dash back to the `--` it was typed as, en-dash to `-`.
    /// Applied live by the editor *and* on save (traits don't cover paste).
    /// Deliberate iOS-only divergence — Android relies on keyboard hints.
    static func sanitizeCommandPunctuation(_ input: String) -> String {
        var result = ""
        result.reserveCapacity(input.count)
        for character in input {
            switch character {
            case "\u{201C}", "\u{201D}", "\u{201E}": result.append("\"")
            case "\u{2018}", "\u{2019}", "\u{201A}": result.append("'")
            case "\u{2014}": result.append("--")
            case "\u{2013}": result.append("-")
            default: result.append(character)
            }
        }
        return result
    }

    func startCreateType() { typeEditorTarget = .create }

    func startEditType(_ type: CustomAgentTypeDto) { typeEditorTarget = .edit(type) }

    /// Save from the editor sheet. Keeps the editor (and the user's draft)
    /// until the save succeeds; the server's 409 details (20-type cap, name
    /// conflict) surface inline via `typeEditorError`.
    func saveCustomType(name: String, command: String) async {
        guard !isSavingType, let target = typeEditorTarget else { return }
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedCommand = Self.sanitizeCommandPunctuation(command)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if let validationError = Self.validateCustomType(name: trimmedName, command: trimmedCommand) {
            typeEditorError = validationError
            return
        }
        isSavingType = true
        defer { isSavingType = false }
        do {
            switch target {
            case .edit(let type):
                // Both fields always go on the wire (Android parity) — the
                // PATCH contract has no empty-body form.
                try await customAgentTypesRepository.updateType(
                    typeId: type.id,
                    name: trimmedName,
                    command: trimmedCommand
                )
            case .create:
                try await customAgentTypesRepository.createType(name: trimmedName, command: trimmedCommand)
            }
            typeEditorTarget = nil  // dismiss only on success
        } catch let apiError as APIError {
            typeEditorError = ConflictDetail.stringOrNil(from: apiError.errorBody)
                ?? "Couldn't save (HTTP \(apiError.code))"
        } catch {
            typeEditorError = "Couldn't save the agent type"
        }
    }

    /// Pessimistic delete; a 403 means the type is already gone elsewhere
    /// (repeat delete / another device) and counts as success — followed by a
    /// best-effort refresh so the cards converge either way.
    /// `typeDeleteTarget` is deliberately not touched here: the alert's
    /// presentation binding clears it on dismissal, and nilling it from this
    /// async flow could tear down a confirmation freshly raised for a
    /// different type.
    func confirmDeleteType(_ type: CustomAgentTypeDto) async {
        guard deletesInFlightTypeIds.insert(type.id).inserted else { return }
        defer { deletesInFlightTypeIds.remove(type.id) }
        do {
            try await customAgentTypesRepository.deleteType(typeId: type.id)
        } catch let apiError as APIError where apiError.code == 403 && !typesAreLocal {
            await refreshCustomTypes()
        } catch let apiError as APIError where apiError.code == 404 && typesAreLocal
            && ConflictDetail.stringOrNil(from: apiError.errorBody) == "Custom agent type not found" {
            // Deleted on this computer already, from another device.
            await refreshCustomTypes()
        } catch {
            self.error = "Failed to delete agent type: \(String(describing: error))"
        }
    }

    // MARK: - Auto Scan submit

    var canStartAutoScan: Bool {
        guard case .stored = selection, !autoScanStarting else { return false }
        if autoScanSetup.isAvailable {
            return autoScanSetup.startBlocker(prompt: autoScanInitialPrompt) == nil
        }
        return claudeEnabled
    }

    /// `POST /api/autoscan/start`, then navigate to the live monitor. Note
    /// this does **not** create a session — the scanner spawns its own,
    /// one per matching issue.
    func startAutoScan() async {
        guard case .stored(let workspaceName) = selection, !autoScanStarting else { return }
        let request: StartScanRequest
        if autoScanSetup.isAvailable {
            guard autoScanSetup.startBlocker(prompt: autoScanInitialPrompt) == nil,
                  let built = autoScanSetup.startRequest(
                      workspaceName: workspaceName,
                      claudeOptions: autoScanClaudeOptions(includesPrompt: false),
                      initialPrompt: Self.blankToNil(autoScanInitialPrompt) ?? ""
                  )
            else { return }
            request = built
        } else {
            request = StartScanRequest(workspace_name: workspaceName, claude_options: autoScanClaudeOptions())
        }
        autoScanStarting = true
        autoScanStartError = nil
        error = nil
        do {
            try await autoScanRepository.startScan(request)
            preferencesStore.setLastUsedWorkspaceName(workspaceName)
            preferencesStore.setLastUsedAutoScanOptions(autoScanLaunchPrefs())
            autoScanStarting = false
            autoScanNavBroadcaster.emit(workspaceName)
        } catch AutoScanStartError.alreadyRunning(let running) {
            // Started elsewhere while the step was open — resolve it the same
            // way the mode card does, by opening the monitor.
            autoScanStarting = false
            autoScanNavBroadcaster.emit(running)
        } catch AutoScanStartError.capacity(let maxScans) {
            autoScanStarting = false
            self.error = "Auto Scan capacity reached (max \(maxScans))."
        } catch AutoScanStartError.rejected(let detail) {
            autoScanStarting = false
            autoScanStartError = detail
        } catch {
            autoScanStarting = false
            self.error = "Failed to start Auto Scan: \(String(describing: error))"
        }
    }

    /// Opens the terminal session on the PC that installs the GitHub CLI or
    /// signs it in, on top of the wizard.
    func runGitHubSetup(_ action: GitHubSetupAction) async {
        guard case .stored(let workspaceName) = selection, !githubSetupStarting else { return }
        githubSetupStarting = true
        defer { githubSetupStarting = false }
        do {
            let response = try await sessionRepository.createGitHubSetupSession(
                workspaceName: workspaceName,
                action: action
            )
            setupNavBroadcaster.emit(response.session_id)
        } catch let apiError as APIError {
            error = ConflictDetail.stringOrNil(from: apiError.errorBody)
                ?? "Couldn't open the terminal on the PC (HTTP \(apiError.code))."
        } catch {
            self.error = "Couldn't open the terminal on the PC: \(String(describing: error))"
        }
    }

    /// The `.task(id:)` key that checks GitHub: the workspace name while the
    /// Auto Scan step shows the GitHub source, else nil.
    var autoScanGitHubLoadKey: String? {
        guard showsAutoScanSetup, autoScanSetup.source == .github else { return nil }
        return autoScanSetup.workspace?.name
    }

    /// The `.task(id:)` key that loads Linear's labels and states.
    var autoScanLinearLoadKey: String? {
        guard showsAutoScanSetup, autoScanSetup.source == .linear, autoScanSetup.hasLinearKey else { return nil }
        return autoScanSetup.workspace?.name
    }

    /// The `.task(id:)` key that loads the PC's Auto Scan templates.
    var showsAutoScanTemplates: Bool { showsAutoScanSetup }

    private var showsAutoScanSetup: Bool {
        step == .config && mode == .autoScan && autoScanSetup.isAvailable
    }

    /// Checks GitHub again when the app comes back to the foreground, for
    /// example after the user signed in on the PC.
    func recheckGitHub() async {
        guard autoScanGitHubLoadKey != nil else { return }
        await autoScanSetup.refreshGitHubStatus()
    }

    /// `worktree` is hardcoded true: the scanner branches a worktree per
    /// issue so concurrent issues stay isolated (Android `submitAutoScan`). An
    /// agent with `capabilities.autoscan` takes the prompt top-level instead.
    func autoScanClaudeOptions(includesPrompt: Bool = true) -> ClaudeOptionsModel {
        ClaudeOptionsModel(
            plan_mode: autoScanPlanMode,
            no_memory: autoScanNoMemory,
            skip_permissions: autoScanSkipPermissions,
            initial_prompt: includesPrompt ? Self.blankToNil(autoScanInitialPrompt) : nil,
            worktree: true,
            model: effectiveAutoScanModel,
            effort: effectiveAutoScanEffort,
            fast_mode: autoScanClaudeFastMode,
            ultracode: autoScanClaudeUltracode,
            append_system_prompt: Self.blankToNil(autoScanClaudeAppendSystemPrompt),
            debug: autoScanClaudeDebug,
            focus_mode: autoScanFocusMode,
            // The older-agent panel has no Code Mode toggle.
            code_mode: autoScanSetup.isAvailable && autoScanSetup.claudeCodeMode
                && autoScanSetup.claudeCodeModeOffered
        )
    }

    /// Claude Code's Auto Scan options as a template or the workspace keeps them.
    func autoScanClaudeScanOptions() -> ClaudeScanOptionsDto {
        ClaudeScanOptionsDto(
            plan_mode: autoScanPlanMode,
            no_memory: autoScanNoMemory,
            skip_permissions: autoScanSkipPermissions,
            model: effectiveAutoScanModel,
            effort: effectiveAutoScanEffort,
            fast_mode: autoScanClaudeFastMode,
            ultracode: autoScanClaudeUltracode,
            append_system_prompt: Self.blankToNil(autoScanClaudeAppendSystemPrompt),
            debug: autoScanClaudeDebug,
            focus_mode: autoScanFocusMode,
            code_mode: autoScanSetup.claudeCodeMode
        )
    }

    /// Claude Code's half of `AutoScanSetupModel.apply(_:)`.
    private func applyAutoScanClaudeOptions(_ options: ClaudeScanOptionsDto) {
        autoScanClaudeModel = options.model
        if let effort = options.effort { autoScanClaudeEffort = effort }
        autoScanPlanMode = options.plan_mode
        autoScanNoMemory = options.no_memory
        autoScanSkipPermissions = options.skip_permissions
        autoScanClaudeFastMode = options.fast_mode
        autoScanClaudeUltracode = options.ultracode
        autoScanClaudeAppendSystemPrompt = options.append_system_prompt ?? ""
        autoScanClaudeDebug = options.debug
        if let focus = options.focus_mode { autoScanFocusMode = focus }
    }

    /// Saves the current Auto Scan choices as the template `name`.
    func saveAutoScanTemplate(name: String) async -> Bool {
        let settings = autoScanSetup.templateSettings(
            claudeOptions: autoScanClaudeScanOptions(),
            initialPrompt: autoScanInitialPrompt
        )
        return await autoScanSetup.saveTemplate(name: name, settings: settings)
    }

    private func autoScanLaunchPrefs() -> ClaudeLaunchPrefs {
        ClaudeLaunchPrefs(
            model: effectiveAutoScanModel,
            effort: effectiveAutoScanEffort,
            fastMode: autoScanClaudeFastMode,
            ultracode: autoScanClaudeUltracode,
            appendSystemPrompt: autoScanClaudeAppendSystemPrompt,
            skipPermissions: autoScanSkipPermissions,
            noMemory: autoScanNoMemory,
            planMode: autoScanPlanMode,
            debug: autoScanClaudeDebug,
            focusMode: autoScanFocusMode,
            codeMode: autoScanSetup.claudeCodeMode
        )
    }

    private static func blankToNil(_ value: String) -> String? {
        value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : value
    }

    /// `nil` for `.autoScan`, which starts a scan instead of creating a
    /// session — every other mode maps onto a request.
    func buildRequest(mode: Mode) -> CreateSessionRequest? {
        let workspaceName: String?
        let cwd: String?
        switch selection {
        case .stored(let name):
            workspaceName = name
            cwd = nil
        case .customPath(let path):
            workspaceName = nil
            cwd = path
        case .none:
            workspaceName = nil
            cwd = nil
        }
        // Worktree/branch apply only to a stored git workspace (`showsGitOptions`);
        // a non-git workspace or a custom path must not leak a stale toggle whose
        // UI is hidden and therefore unclearable.
        let gitEligible = showsGitOptions
        let effectiveWorktree = gitEligible ? worktree : false
        let effectiveBranch = (gitEligible && !branchName.trimmingCharacters(in: .whitespaces).isEmpty)
            ? branchName : nil
        let effectiveBase = effectiveWorktree ? effectiveBaseBranch : nil

        switch mode {
        case .autoScan:
            return nil
        case .standard:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                claude_options: claudeOptions(
                    worktree: effectiveWorktree,
                    branchName: effectiveBranch,
                    baseBranch: effectiveBase,
                    codeMode: claudeCodeMode && (!claudeUsesChat || claudeChatCodeMode)
                ),
                ui: claudeUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .codex:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "codex",
                codex_options: codexOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: codexUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .antigravity:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "antigravity",
                antigravity_options: antigravityOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: antigravityUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .opencode:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "opencode",
                opencode_options: opencodeOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: opencodeUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .copilot:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "copilot",
                copilot_options: copilotOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: copilotUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .cursor:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "cursor",
                cursor_options: cursorOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: cursorUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .junie:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "junie",
                junie_options: junieOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: junieUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .pi:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "pi",
                pi_options: piOptions(worktree: effectiveWorktree, branchName: effectiveBranch, baseBranch: effectiveBase),
                ui: piUsesChat ? "chat" : "terminal",
                rich_answers: richAnswersField(mode)
            )
        case .shell:
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                worktree: effectiveWorktree,
                branch_name: effectiveBranch,
                base_branch: effectiveBase
            )
        case .custom(let id):
            // Plain-terminal semantics plus the `cli` discriminator. Only the
            // type id goes on the wire: the command comes from the computer's
            // own list, or from the relay for an agent without one. The
            // client never sends it.
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "custom_\(id)",
                worktree: effectiveWorktree,
                branch_name: effectiveBranch,
                base_branch: effectiveBase
            )
        }
    }

    /// `codeMode` comes from the caller: a chat sends it only when the agent's
    /// chat honours it.
    private func claudeOptions(
        worktree: Bool,
        branchName: String?,
        baseBranch: String? = nil,
        codeMode: Bool = false
    ) -> ClaudeOptionsModel {
        ClaudeOptionsModel(
            no_memory: noMemory,
            skip_permissions: skipPermissions,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch,
            model: effectiveClaudeModel,
            effort: effectiveClaudeEffort,
            fast_mode: claudeFastMode,
            ultracode: claudeUltracode,
            append_system_prompt: Self.blankToNil(claudeAppendSystemPrompt),
            debug: claudeDebug,
            focus_mode: focusMode,
            code_mode: codeMode
        )
    }

    private func codexOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> CodexOptionsModel {
        CodexOptionsModel(
            model: codexModel,
            sandbox: codexSandbox,
            approval: codexApproval,
            reasoning_effort: codexReasoningEffort,
            full_auto: codexFullAuto,
            auto_review: codexAutoReviewOn,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    private func antigravityOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> AntigravityOptionsModel {
        AntigravityOptionsModel(
            model: antigravityModel,
            skip_permissions: antigravitySkipPermissions,
            sandbox: antigravitySandbox,
            add_dirs: Self.parseAddDirs(antigravityAddDirs),
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    private func opencodeOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> OpenCodeOptionsModel {
        OpenCodeOptionsModel(
            auto_approve: opencodeAutoApprove,
            code_mode: opencodeCodeMode,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    /// The request of `connectOpenCodeProvider()`; nil until a workspace or a
    /// folder is selected. No wizard option applies to a sign-in.
    func connectRequest() -> CreateSessionRequest? {
        let workspaceName: String?
        let cwd: String?
        switch selection {
        case .stored(let name):
            workspaceName = name
            cwd = nil
        case .customPath(let path):
            workspaceName = nil
            cwd = path
        case .none:
            return nil
        }
        return CreateSessionRequest(
            cwd: cwd,
            workspace_name: workspaceName,
            cli: "opencode",
            opencode_options: OpenCodeOptionsModel(
                auto_approve: false,
                connect: true,
                worktree: false,
                branch_name: nil,
                base_branch: nil
            ),
            ui: "terminal"
        )
    }

    private func copilotOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> CopilotOptionsModel {
        CopilotOptionsModel(
            allow_all: copilotAllowAll,
            sandbox: copilotSandbox && copilotSandboxSupported,
            fusion_tier: copilotFusionSupported ? copilotFusionTier : nil,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    private func cursorOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> CursorOptionsModel {
        CursorOptionsModel(
            force: cursorForce,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    private func junieOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> JunieOptionsModel {
        JunieOptionsModel(
            plan_mode: juniePlanMode,
            brave: junieBrave,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    private func piOptions(worktree: Bool, branchName: String?, baseBranch: String? = nil) -> PiOptionsModel {
        PiOptionsModel(
            code_mode: piCodeMode,
            worktree: worktree,
            branch_name: branchName,
            base_branch: baseBranch
        )
    }

    private func codexLaunchPrefs() -> CodexLaunchPrefs {
        CodexLaunchPrefs(
            model: codexModel,
            sandbox: codexSandbox,
            approval: codexApproval,
            fullAuto: codexFullAuto,
            autoReview: codexAutoReview,
            reasoningEffort: codexReasoningEffort,
            terminalUI: codexTerminalUI
        )
    }

    // MARK: - Continue a session

    /// Continues a stored conversation in a new chat session with the current
    /// options of its agent (never in a worktree). It runs in the selected
    /// workspace when that is the conversation's folder, otherwise in its folder
    /// alone.
    func continueRequest(for stored: ChatStoredSession) -> CreateSessionRequest {
        let folder = stored.cwd ?? continueFolder
        var workspaceName: String?
        if case .stored(let name) = selection, let path = selectedWorkspace?.path, let folder,
           Self.samePath(path, folder) {
            workspaceName = name
        }
        let cwd = workspaceName == nil ? folder : nil
        let richAnswers = mode.flatMap(richAnswersField)
        if mode == .codex {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "codex",
                codex_options: codexOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        if mode == .antigravity {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "antigravity",
                antigravity_options: antigravityOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        if mode == .opencode {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "opencode",
                opencode_options: opencodeOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        if mode == .copilot {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "copilot",
                copilot_options: copilotOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        if mode == .cursor {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "cursor",
                cursor_options: cursorOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        if mode == .junie {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "junie",
                junie_options: junieOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        if mode == .pi {
            return CreateSessionRequest(
                cwd: cwd,
                workspace_name: workspaceName,
                cli: "pi",
                pi_options: piOptions(worktree: false, branchName: nil),
                ui: "chat",
                chat_resume_id: stored.session_id,
                rich_answers: richAnswers
            )
        }
        return CreateSessionRequest(
            cwd: cwd,
            workspace_name: workspaceName,
            cli: "claude",
            claude_options: claudeOptions(
                worktree: false,
                branchName: nil,
                codeMode: claudeCodeMode && claudeChatCodeMode
            ),
            ui: "chat",
            chat_resume_id: stored.session_id,
            rich_answers: richAnswers
        )
    }

    /// Opens the session that already shows `stored`, or continues it in a new one.
    func continueSession(_ stored: ChatStoredSession) async {
        if let open = stored.open_session_id, !open.isEmpty {
            navBroadcaster.emit(open)
            return
        }
        guard !submitting else { return }
        // Pinned with the request: the options saved are the agent's that ran.
        let launchMode = mode
        submitting = true
        error = nil
        do {
            let response = try await sessionRepository.createSession(continueRequest(for: stored))
            submitting = false
            preferencesStore.setLastUsedSessionId(response.session_id)
            if let launchMode { persistLaunchPrefs(mode: launchMode) }
            navBroadcaster.emit(response.session_id)
        } catch let apiError as APIError where mode == .codex && apiError.errorBody.contains("codex_auth_required") {
            submitting = false
            pendingCodexContinue = stored
            showCodexLogin = true
        } catch let apiError as APIError where Self.chatUnavailableDetail(apiError.errorBody) != nil {
            submitting = false
            error = Self.chatUnavailableMessage(Self.chatUnavailableDetail(apiError.errorBody))
        } catch {
            submitting = false
            self.error = "Failed to continue the session: \(Self.failureReason(error))"
        }
    }

    static func samePath(_ lhs: String, _ rhs: String) -> Bool {
        PathCompletion.trimTrailingSeparator(lhs) == PathCompletion.trimTrailingSeparator(rhs)
    }

    /// The `detail` of a `503 {chat_unavailable: true}` — flat through the
    /// relay, nested under `detail` from the agent directly; nil otherwise.
    static func chatUnavailableDetail(_ errorBody: String) -> String? {
        guard
            let data = errorBody.data(using: .utf8),
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        if object["chat_unavailable"] as? Bool == true {
            return object["detail"] as? String ?? ""
        }
        if let nested = object["detail"] as? [String: Any], nested["chat_unavailable"] as? Bool == true {
            return nested["detail"] as? String ?? ""
        }
        return nil
    }

    static func chatUnavailableMessage(_ detail: String?) -> String {
        let hint = "Choose Terminal under Open sessions in to use the classic terminal."
        guard let detail, !detail.isEmpty else { return "The chat view is not available. " + hint }
        return detail.hasSuffix(".") ? "\(detail) \(hint)" : "\(detail). \(hint)"
    }

    private func claudeLaunchPrefs() -> ClaudeLaunchPrefs {
        ClaudeLaunchPrefs(
            model: effectiveClaudeModel,
            effort: effectiveClaudeEffort,
            fastMode: claudeFastMode,
            ultracode: claudeUltracode,
            appendSystemPrompt: claudeAppendSystemPrompt,
            skipPermissions: skipPermissions,
            noMemory: noMemory,
            debug: claudeDebug,
            focusMode: focusMode,
            terminalUI: terminalUI,
            codeMode: claudeCodeMode
        )
    }

    private func persistLastUsed(
        selection: WorkspaceSelection,
        scopeKey: String?,
        mode: Mode,
        savesLaunchPrefs: Bool,
        response: SessionResponse
    ) {
        switch selection {
        case .stored(let name):
            preferencesStore.setLastUsedWorkspaceName(name)
        case .customPath(let path):
            // An ad-hoc directory is remembered as a per-agent recent and
            // deliberately never as the last-used workspace, so reopening the wizard
            // still defaults to the last real workspace. Re-validated because
            // `setCustomPath` assigns `selection` even when the draft is invalid.
            if let scopeKey, Self.validateCustomPath(path) == nil {
                preferencesStore.addRecentCustomPath(agentKey: scopeKey, path: path)
                refreshRecentCustomPaths()
            }
        case .none:
            break
        }
        preferencesStore.setLastUsedSessionId(response.session_id)
        if savesLaunchPrefs { persistLaunchPrefs(mode: mode) }
    }

    /// Remembers the agent's launch options for its next session.
    private func persistLaunchPrefs(mode: Mode) {
        if let kind = mode.chatKind {
            preferencesStore.setLastUsedRichAnswers(richAnswersOn(mode), kind: kind)
        }
        switch mode {
        case .standard:
            preferencesStore.setLastUsedClaudeOptions(claudeLaunchPrefs())
        case .codex:
            preferencesStore.setLastUsedCodexOptions(codexLaunchPrefs())
        case .antigravity:
            preferencesStore.setLastUsedAntigravityOptions(AntigravityLaunchPrefs(
                model: antigravityModel,
                skipPermissions: antigravitySkipPermissions,
                sandbox: antigravitySandbox,
                terminalUI: antigravityTerminalUI
            ))
        case .opencode:
            preferencesStore.setLastUsedOpenCodeOptions(OpenCodeLaunchPrefs(
                autoApprove: opencodeAutoApprove,
                terminalUI: opencodeTerminalUI,
                codeMode: opencodeCodeMode
            ))
        case .copilot:
            preferencesStore.setLastUsedCopilotOptions(CopilotLaunchPrefs(
                allowAll: copilotAllowAll,
                sandbox: copilotSandbox,
                fusionTier: copilotFusionTier,
                terminalUI: copilotTerminalUI
            ))
        case .cursor:
            preferencesStore.setLastUsedCursorOptions(CursorLaunchPrefs(
                force: cursorForce,
                terminalUI: cursorTerminalUI
            ))
        case .junie:
            preferencesStore.setLastUsedJunieOptions(JunieLaunchPrefs(
                planMode: juniePlanMode,
                brave: junieBrave,
                terminalUI: junieTerminalUI
            ))
        case .pi:
            preferencesStore.setLastUsedPiOptions(PiLaunchPrefs(terminalUI: piTerminalUI, codeMode: piCodeMode))
        // Auto Scan persists its own bucket from `startAutoScan`, which never
        // routes through `create()`.
        case .autoScan, .shell, .custom:
            break
        }
    }

    // MARK: - Prefill

    private func applyPrefill() {
        richAnswers = preferencesStore.getLastUsedRichAnswers()
        if let claude = preferencesStore.getLastUsedClaudeOptions() {
            claudeModel = claude.model
            claudeEffort = claude.effort
            claudeFastMode = claude.fastMode
            claudeUltracode = claude.ultracode
            claudeAppendSystemPrompt = claude.appendSystemPrompt
            skipPermissions = claude.skipPermissions
            noMemory = claude.noMemory
            claudeDebug = claude.debug
            focusMode = claude.focusMode
            terminalUI = claude.terminalUI
            claudeCodeMode = claude.codeMode
        }
        if let autoScan = preferencesStore.getLastUsedAutoScanOptions() {
            autoScanClaudeModel = autoScan.model
            autoScanClaudeEffort = autoScan.effort
            autoScanClaudeFastMode = autoScan.fastMode
            autoScanClaudeUltracode = autoScan.ultracode
            autoScanClaudeAppendSystemPrompt = autoScan.appendSystemPrompt
            autoScanSkipPermissions = autoScan.skipPermissions
            autoScanNoMemory = autoScan.noMemory
            autoScanPlanMode = autoScan.planMode
            autoScanClaudeDebug = autoScan.debug
            autoScanFocusMode = autoScan.focusMode
            autoScanSetup.claudeCodeMode = autoScan.codeMode
        }
        if let codex = preferencesStore.getLastUsedCodexOptions() {
            codexModel = codex.model
            codexSandbox = codex.sandbox
            codexApproval = codex.approval
            codexFullAuto = codex.fullAuto
            codexAutoReview = codex.autoReview
            codexReasoningEffort = codex.reasoningEffort
            codexTerminalUI = codex.terminalUI
        }
        if let antigravity = preferencesStore.getLastUsedAntigravityOptions() {
            antigravityModel = antigravity.model
            antigravitySkipPermissions = antigravity.skipPermissions
            antigravitySandbox = antigravity.sandbox && !antigravity.skipPermissions
            antigravityTerminalUI = antigravity.terminalUI
        }
        if let opencode = preferencesStore.getLastUsedOpenCodeOptions() {
            opencodeAutoApprove = opencode.autoApprove
            opencodeTerminalUI = opencode.terminalUI
            opencodeCodeMode = opencode.codeMode
        }
        if let copilot = preferencesStore.getLastUsedCopilotOptions() {
            copilotAllowAll = copilot.allowAll
            copilotSandbox = copilot.sandbox
            copilotFusionTier = copilot.fusionTier
            copilotTerminalUI = copilot.terminalUI
        }
        if let cursor = preferencesStore.getLastUsedCursorOptions() {
            cursorForce = cursor.force
            cursorTerminalUI = cursor.terminalUI
        }
        if let junie = preferencesStore.getLastUsedJunieOptions() {
            juniePlanMode = junie.planMode
            junieBrave = junie.brave
            junieTerminalUI = junie.terminalUI
        }
        if let pi = preferencesStore.getLastUsedPiOptions() {
            piTerminalUI = pi.terminalUI
            piCodeMode = pi.codeMode
        }
    }

    /// The chosen workspace wins over the last-used one. A name the agent does
    /// not list (deleted or renamed since the drawer showed it) leaves the
    /// wizard on its first step. The screen runs the mode step's probe on the
    /// step change, so it runs here too.
    private func applyInitialWorkspace() {
        guard !didApplyInitialWorkspace, let name = initialWorkspace else { return }
        didApplyInitialWorkspace = true
        guard case .none = selection, workspaces.contains(where: { $0.name == name }) else { return }
        selection = .stored(name)
        step = .modePick
    }

    /// What the mode step names as the chosen place: the workspace, or the
    /// last folder of a typed path.
    var chosenWorkspaceLabel: String? {
        switch selection {
        case .none: nil
        case .stored(let name): name
        case .customPath(let path): path.isEmpty ? nil : SessionsTree.folderName(path)
        }
    }

    private func applyWorkspacePrefill() {
        guard case .none = selection,
              let lastName = preferencesStore.getLastUsedWorkspaceName(),
              workspaces.contains(where: { $0.name == lastName })
        else { return }
        selection = .stored(lastName)
    }

    var selectedWorkspace: WorkspaceInfo? {
        guard case .stored(let name) = selection else { return nil }
        return workspaces.first { $0.name == name }
    }

    /// Worktree/branch fields apply only to a stored git workspace.
    var showsGitOptions: Bool {
        selectedWorkspace?.is_git == true
    }

    static func parseAddDirs(_ input: String) -> [String] {
        // Scalar-level separator set (not `split(whereSeparator:)`): Swift treats
        // `\r\n` as one grapheme, so a Character comparison never matches CRLF —
        // splitting on the CharacterSet handles LF, CR, CRLF, and commas alike.
        input
            .components(separatedBy: CharacterSet(charactersIn: "\n\r,"))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    /// The agent refuses a directory that looks like a flag (`-…`).
    static func addDirsError(_ input: String) -> String? {
        parseAddDirs(input).contains { $0.hasPrefix("-") } ? "Directories must not start with \"-\"" : nil
    }

    static func validateCustomPath(_ input: String) -> String? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return "Path is required" }
        let isPosixAbsolute = trimmed.hasPrefix("/")
        let isWindowsAbsolute = trimmed.range(of: "^[A-Za-z]:[\\\\/]", options: .regularExpression) != nil
            || trimmed.hasPrefix("\\\\")
        if !(isPosixAbsolute || isWindowsAbsolute) { return "Path must be absolute" }
        return nil
    }
}

/// Codex's sandbox × approval shortcuts in the create-session wizard.
/// `autoReview` is Codex `--approve-for-me`, offered only where the agent
/// advertises `capabilities.cli.codex.auto_review`.
enum CodexAutonomyPreset: CaseIterable {
    case readOnly, auto, autoReview, fullAccess

    var title: String {
        switch self {
        case .readOnly: return "Read only"
        case .auto: return "Auto"
        case .autoReview: return "Auto review"
        case .fullAccess: return "Full access"
        }
    }

    var subtitle: String {
        switch self {
        case .readOnly: return "Reads the workspace; asks before any change."
        case .auto: return "Edits within the workspace; asks before risky actions."
        case .autoReview:
            return "Edits within the workspace; a Codex reviewer approves safe requests. Uses extra Codex usage."
        case .fullAccess: return "No sandbox or approval prompts (--yolo)."
        }
    }

    /// The sandbox `--approve-for-me` sets itself for `autoReview`, so an
    /// older agent that drops `auto_review` still asks a person.
    var sandbox: String {
        switch self {
        case .readOnly: return "read-only"
        case .auto, .autoReview: return "workspace-write"
        case .fullAccess: return "danger-full-access"
        }
    }

    var approval: String { self == .fullAccess ? "never" : "on-request" }

    /// The presets to offer: Auto review only where the agent advertises it.
    static func offered(autoReviewSupported: Bool) -> [CodexAutonomyPreset] {
        allCases.filter { $0 != .autoReview || autoReviewSupported }
    }

    /// The preset a sandbox / approval pair matches; nil for a hand-picked pair
    /// `autoReview` is the effective choice (chosen and advertised).
    static func matching(
        sandbox: String,
        approval: String,
        fullAuto: Bool,
        autoReview: Bool = false
    ) -> CodexAutonomyPreset? {
        if fullAuto { return .fullAccess }
        if autoReview { return .autoReview }
        guard approval == "on-request" else { return nil }
        switch sandbox {
        case "read-only": return .readOnly
        case "workspace-write": return .auto
        default: return nil
        }
    }
}
