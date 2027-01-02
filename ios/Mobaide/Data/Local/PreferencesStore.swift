import Foundation

/// Mirror of Android `PreferencesStore` (plain DataStore file
/// "mobaide_prefs"): non-secret app preferences, including the
/// `last_used_*` keys and per-workspace/per-agent dynamic caches.
struct PreferencesStore: @unchecked Sendable {
    static let suiteName = "mobaide_prefs"

    static let keyLastUsedWorkspaceName = "last_used_project_name"
    static let keyLastUsedSessionId = "last_used_session_id"
    static let keyLastUsedClaudeOptions = "last_used_claude_options"
    static let keyLastUsedAutoScanOptions = "last_used_auto_scan_options"
    static let keyLastUsedCodexOptions = "last_used_codex_options"
    static let keyLastUsedAntigravityOptions = "last_used_antigravity_options"
    static let keyLastUsedOpenCodeOptions = "last_used_opencode_options"
    static let keyLastUsedCopilotOptions = "last_used_copilot_options"
    static let keyLastUsedCursorOptions = "last_used_cursor_options"
    static let keyLastUsedJunieOptions = "last_used_junie_options"
    static let keyLastUsedPiOptions = "last_used_pi_options"
    static let keyLastUsedRichAnswers = "last_used_rich_answers"
    static let keyTerminalDisplayMode = "terminal_display_mode"
    static let keyTerminalStaticColumns = "terminal_static_columns"
    static let keyVoiceCleanupNoticeSeen = "voice_cleanup_notice_seen"
    static let keyChatFocusView = "chat_focus_view"
    static let keyAutoScanTipsHidden = "autoscan_tips_hidden"
    static let keySessionsPanelCollapsed = "sessions_panel_collapsed"
    // Device-local, not account-scoped (device backups carry them): no sign-out
    // sweep touches them, since the store's quota follows the device's store
    // account, not the Mobaide one.
    static let keyReviewLaunchCount = "review_prompt_launch_count"
    static let keyReviewGoodSessions = "review_prompt_good_sessions"
    static let keyReviewLastRequestedAt = "review_prompt_last_requested_at"
    /// Same key as the web client's `localStorage` entry.
    static let keyThemePreference = "mobaide-theme"

    static let attentionSeenPrefix = "attention_seen::"
    static let recentCustomPathsPrefix = "recent_custom_paths::"
    static let voiceMicHiddenPrefix = "voice_mic_hidden::"
    /// Outside every sign-out sweep on purpose: the `agent_paired` conversion
    /// is once per account, so signing back in must find the outcome.

    static let maxRecentCustomPaths = 5
    static let maxRecentShortcutChords = 10

    static func linearLabelsKey(workspaceName: String) -> String { "linear_labels::\(workspaceName)" }
    static func linearStatesKey(workspaceName: String) -> String { "linear_states::\(workspaceName)" }
    static func recentCustomPathsKey(agentKey: String) -> String { "\(recentCustomPathsPrefix)\(agentKey)" }
    static func recentShortcutChordsKey(kindKey: String) -> String { "recent_shortcut_chords::\(kindKey)" }
    static func attentionSeenKey(agentKey: String) -> String { "\(attentionSeenPrefix)\(agentKey)" }
    static func voiceMicHiddenKey(agentKey: String) -> String { "\(voiceMicHiddenPrefix)\(agentKey)" }

    // UserDefaults is documented thread-safe; this struct holds no other
    // mutable state, hence @unchecked Sendable.
    private let defaults: UserDefaults

    init(defaults: UserDefaults = UserDefaults(suiteName: PreferencesStore.suiteName) ?? .standard) {
        self.defaults = defaults
    }

    func getLastUsedWorkspaceName() -> String? {
        defaults.string(forKey: Self.keyLastUsedWorkspaceName)
    }

    func setLastUsedWorkspaceName(_ name: String?) {
        setOrRemove(name, forKey: Self.keyLastUsedWorkspaceName)
    }

    func getLastUsedSessionId() -> String? {
        defaults.string(forKey: Self.keyLastUsedSessionId)
    }

    func setLastUsedSessionId(_ id: String?) {
        setOrRemove(id, forKey: Self.keyLastUsedSessionId)
    }

    func getLastUsedClaudeOptions() -> ClaudeLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedClaudeOptions)
    }

    func setLastUsedClaudeOptions(_ prefs: ClaudeLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedClaudeOptions)
    }

    /// Auto Scan's own bucket. Kept separate from the Claude Code bucket so the
    /// two wizard modes never pre-fill each other (Android parity).
    func getLastUsedAutoScanOptions() -> ClaudeLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedAutoScanOptions)
    }

    func setLastUsedAutoScanOptions(_ prefs: ClaudeLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedAutoScanOptions)
    }

    func getLastUsedCodexOptions() -> CodexLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedCodexOptions)
    }

    func setLastUsedCodexOptions(_ prefs: CodexLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedCodexOptions)
    }

    func getLastUsedAntigravityOptions() -> AntigravityLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedAntigravityOptions)
    }

    func setLastUsedAntigravityOptions(_ prefs: AntigravityLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedAntigravityOptions)
    }

    func getLastUsedOpenCodeOptions() -> OpenCodeLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedOpenCodeOptions)
    }

    func setLastUsedOpenCodeOptions(_ prefs: OpenCodeLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedOpenCodeOptions)
    }

    func getLastUsedCopilotOptions() -> CopilotLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedCopilotOptions)
    }

    func setLastUsedCopilotOptions(_ prefs: CopilotLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedCopilotOptions)
    }

    func getLastUsedCursorOptions() -> CursorLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedCursorOptions)
    }

    func setLastUsedCursorOptions(_ prefs: CursorLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedCursorOptions)
    }

    func getLastUsedJunieOptions() -> JunieLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedJunieOptions)
    }

    func setLastUsedJunieOptions(_ prefs: JunieLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedJunieOptions)
    }

    func getLastUsedPiOptions() -> PiLaunchPrefs? {
        decodeBlob(forKey: Self.keyLastUsedPiOptions)
    }

    func setLastUsedPiOptions(_ prefs: PiLaunchPrefs) {
        encodeBlob(prefs, forKey: Self.keyLastUsedPiOptions)
    }

    /// The "Rich answers (beta)" choice of each agent kind's chats; a kind
    /// without an entry is off. Until the map names Claude Code or Codex, the
    /// choice an older build saved in that agent's own blob counts.
    func getLastUsedRichAnswers() -> [String: Bool] {
        struct LegacyBlob: Decodable {
            let richAnswers: Bool?
        }
        var choices: [String: Bool] = [:]
        for (kind, key) in [("claude", Self.keyLastUsedClaudeOptions), ("codex", Self.keyLastUsedCodexOptions)] {
            let blob: LegacyBlob? = decodeBlob(forKey: key)
            choices[kind] = blob?.richAnswers
        }
        let saved: [String: Bool]? = decodeBlob(forKey: Self.keyLastUsedRichAnswers)
        return choices.merging(saved ?? [:]) { _, savedChoice in savedChoice }
    }

    func setLastUsedRichAnswers(_ on: Bool, kind: String) {
        var choices = getLastUsedRichAnswers()
        choices[kind] = on
        encodeBlob(choices, forKey: Self.keyLastUsedRichAnswers)
    }

    func getTerminalDisplayMode() -> TerminalDisplayMode {
        TerminalDisplayMode(storage: defaults.string(forKey: Self.keyTerminalDisplayMode))
    }

    func setTerminalDisplayMode(_ mode: TerminalDisplayMode) {
        defaults.set(mode.rawValue, forKey: Self.keyTerminalDisplayMode)
    }

    func getTerminalStaticColumns() -> Int {
        guard let stored = defaults.object(forKey: Self.keyTerminalStaticColumns) as? Int else {
            return TerminalDisplayDefaults.staticColumns
        }
        return TerminalDisplayDefaults.clampColumns(stored)
    }

    func setTerminalStaticColumns(_ columns: Int) {
        defaults.set(TerminalDisplayDefaults.clampColumns(columns), forKey: Self.keyTerminalStaticColumns)
    }

    func getThemePreference() -> ThemePreference {
        ThemePreference(storage: defaults.string(forKey: Self.keyThemePreference))
    }

    func setThemePreference(_ preference: ThemePreference) {
        defaults.set(preference.rawValue, forKey: Self.keyThemePreference)
    }

    func incrementReviewLaunchCount() {
        defaults.set(defaults.integer(forKey: Self.keyReviewLaunchCount) + 1, forKey: Self.keyReviewLaunchCount)
    }

    /// Counts one more good session and returns the counters as written.
    func incrementReviewGoodSessions() -> ReviewPromptState {
        let goodSessions = defaults.integer(forKey: Self.keyReviewGoodSessions) + 1
        defaults.set(goodSessions, forKey: Self.keyReviewGoodSessions)
        let lastRequestedAt = (defaults.object(forKey: Self.keyReviewLastRequestedAt) as? Double)
            .map { Date(timeIntervalSince1970: $0) }
        return ReviewPromptState(
            launchCount: defaults.integer(forKey: Self.keyReviewLaunchCount),
            goodSessions: goodSessions,
            lastRequestedAt: lastRequestedAt
        )
    }

    /// Starts the cooldown and the next run of good sessions from zero.
    func markReviewRequested(at date: Date) {
        defaults.set(date.timeIntervalSince1970, forKey: Self.keyReviewLastRequestedAt)
        defaults.set(0, forKey: Self.keyReviewGoodSessions)
    }

    /// Whether the user hid the session mic for this agent (undone in
    /// the agent settings → Voice input).
    func isVoiceMicHidden(agentKey: String) -> Bool {
        defaults.bool(forKey: Self.voiceMicHiddenKey(agentKey: agentKey))
    }

    func setVoiceMicHidden(agentKey: String, hidden: Bool) {
        if hidden {
            defaults.set(true, forKey: Self.voiceMicHiddenKey(agentKey: agentKey))
        } else {
            defaults.removeObject(forKey: Self.voiceMicHiddenKey(agentKey: agentKey))
        }
    }

    /// The user pressed "Got it" on the notice shown before the first cleanup
    /// opt-in on this device.
    func isVoiceCleanupNoticeSeen() -> Bool {
        defaults.bool(forKey: Self.keyVoiceCleanupNoticeSeen)
    }

    func setVoiceCleanupNoticeSeen() {
        defaults.set(true, forKey: Self.keyVoiceCleanupNoticeSeen)
    }

    /// Chat focus view: answers and questions only, thinking and tool calls
    /// folded into one row per run. On when never set; one setting for every chat.
    func isChatFocusView() -> Bool {
        defaults.object(forKey: Self.keyChatFocusView) as? Bool ?? true
    }

    func setChatFocusView(_ on: Bool) {
        defaults.set(on, forKey: Self.keyChatFocusView)
    }

    /// The Auto Scan wizard's tips were hidden on this device.
    func isAutoScanTipsHidden() -> Bool {
        defaults.bool(forKey: Self.keyAutoScanTipsHidden)
    }

    func setAutoScanTipsHidden(_ hidden: Bool) {
        defaults.set(hidden, forKey: Self.keyAutoScanTipsHidden)
    }

    /// The sessions panel's folded tree nodes, oldest first. Stored data is
    /// untrusted: only the string entries survive.
    func getSessionsPanelCollapsed() -> [String] {
        (defaults.array(forKey: Self.keySessionsPanelCollapsed) ?? []).compactMap { $0 as? String }
    }

    func setSessionsPanelCollapsed(_ keys: [String]) {
        defaults.set(keys, forKey: Self.keySessionsPanelCollapsed)
    }

    func getCachedLinearLabels(workspaceName: String) -> [LinearLabelDto] {
        decodeBlob(forKey: Self.linearLabelsKey(workspaceName: workspaceName)) ?? []
    }

    func setCachedLinearLabels(workspaceName: String, labels: [LinearLabelDto]) {
        encodeBlob(labels, forKey: Self.linearLabelsKey(workspaceName: workspaceName))
    }

    func getCachedLinearStates(workspaceName: String) -> [LinearStateDto] {
        decodeBlob(forKey: Self.linearStatesKey(workspaceName: workspaceName)) ?? []
    }

    func setCachedLinearStates(workspaceName: String, states: [LinearStateDto]) {
        encodeBlob(states, forKey: Self.linearStatesKey(workspaceName: workspaceName))
    }

    func getRecentCustomPaths(agentKey: String) -> [String] {
        decodeBlob(forKey: Self.recentCustomPathsKey(agentKey: agentKey)) ?? []
    }

    /// Prepend `path`, dedupe, cap at `maxRecentCustomPaths` (most-recent-first).
    func addRecentCustomPath(agentKey: String, path: String) {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var paths = getRecentCustomPaths(agentKey: agentKey).filter { $0 != trimmed }
        paths.insert(trimmed, at: 0)
        encodeBlob(
            Array(paths.prefix(Self.maxRecentCustomPaths)),
            forKey: Self.recentCustomPathsKey(agentKey: agentKey)
        )
    }

    /// Drop `path` from the agent's bucket, matching on the same trimmed exact
    /// string `addRecentCustomPath` dedupes on.
    func removeRecentCustomPath(agentKey: String, path: String) {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        let key = Self.recentCustomPathsKey(agentKey: agentKey)
        let remaining = getRecentCustomPaths(agentKey: agentKey).filter { $0 != trimmed }
        // Drop the key outright once emptied rather than parking an "[]" blob:
        // `setOrRemove` / `removeAllAttentionSeen` set the same
        // remove-don't-blank precedent.
        if remaining.isEmpty {
            defaults.removeObject(forKey: key)
        } else {
            encodeBlob(remaining, forKey: key)
        }
    }

    /// Recently sent shortcut chords for one session kind, most-recent-first,
    /// as `KeyChord` tokens (Android `getRecentShortcutChords`).
    func getRecentShortcutChords(kindKey: String) -> [String] {
        decodeBlob(forKey: Self.recentShortcutChordsKey(kindKey: kindKey)) ?? []
    }

    /// Prepend `token`, dedupe, cap at `maxRecentShortcutChords` (MRU bump-to-front).
    func addRecentShortcutChord(kindKey: String, token: String) {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var tokens = getRecentShortcutChords(kindKey: kindKey).filter { $0 != trimmed }
        tokens.insert(trimmed, at: 0)
        encodeBlob(
            Array(tokens.prefix(Self.maxRecentShortcutChords)),
            forKey: Self.recentShortcutChordsKey(kindKey: kindKey)
        )
    }

    func getAttentionSeen(agentKey: String) -> AttentionSeenRecord {
        decodeBlob(forKey: Self.attentionSeenKey(agentKey: agentKey)) ?? AttentionSeenRecord()
    }

    func setAttentionSeen(agentKey: String, record: AttentionSeenRecord) {
        encodeBlob(record, forKey: Self.attentionSeenKey(agentKey: agentKey))
    }

    /// Drop every agent's attention bucket at sign-out.
    func removeAllAttentionSeen() {
        removeAll(withPrefix: Self.attentionSeenPrefix)
    }

    /// Drop every agent's recent-directory bucket at sign-out. The paths name
    /// the user's workstation, so they must not outlive the account that typed
    /// them — an agent switch keeps them (see `SessionManager.agentDisconnect`).
    func removeAllRecentCustomPaths() {
        removeAll(withPrefix: Self.recentCustomPathsPrefix)
    }

    /// Sweep a per-agent key family. Cleared by prefix rather than by the
    /// current agent key, which may already be gone by sign-out, and which
    /// would in any case strand every previously-connected agent's bucket.
    private func removeAll(withPrefix prefix: String) {
        for key in defaults.dictionaryRepresentation().keys where key.hasPrefix(prefix) {
            defaults.removeObject(forKey: key)
        }
    }

    private func setOrRemove(_ value: String?, forKey key: String) {
        if let value {
            defaults.set(value, forKey: key)
        } else {
            defaults.removeObject(forKey: key)
        }
    }

    private func decodeBlob<T: Decodable>(forKey key: String) -> T? {
        guard let raw = defaults.string(forKey: key) else { return nil }
        return try? WireJSON.decoder().decode(T.self, from: Data(raw.utf8))
    }

    private func encodeBlob<T: Encodable>(_ value: T, forKey key: String) {
        guard let encoded = try? WireJSON.encoder().encode(value) else { return }
        defaults.set(String(decoding: encoded, as: UTF8.self), forKey: key)
    }
}
