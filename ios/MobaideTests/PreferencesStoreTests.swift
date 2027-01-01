import XCTest
@testable import Mobaide

final class PreferencesStoreTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var store: PreferencesStore!

    override func setUp() {
        super.setUp()
        suiteName = "prefs-tests-\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)
        store = PreferencesStore(defaults: defaults)
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        super.tearDown()
    }

    func testLastUsedKeysRoundTripAndNilRemoves() {
        store.setLastUsedWorkspaceName("proj")
        store.setLastUsedSessionId("s1")
        XCTAssertEqual(store.getLastUsedWorkspaceName(), "proj")
        XCTAssertEqual(store.getLastUsedSessionId(), "s1")

        store.setLastUsedWorkspaceName(nil)
        XCTAssertNil(store.getLastUsedWorkspaceName())
        XCTAssertNil(defaults.object(forKey: PreferencesStore.keyLastUsedWorkspaceName))
    }

    func testLaunchPrefsBlobsRoundTripWithDefaults() {
        XCTAssertNil(store.getLastUsedClaudeOptions())

        store.setLastUsedClaudeOptions(ClaudeLaunchPrefs(model: "opus", ultracode: true))
        let claude = store.getLastUsedClaudeOptions()
        XCTAssertEqual(claude?.model, "opus")
        XCTAssertEqual(claude?.ultracode, true)
        XCTAssertEqual(claude?.effort, "high", "Kotlin default")

        store.setLastUsedCodexOptions(CodexLaunchPrefs(fullAuto: true))
        XCTAssertEqual(store.getLastUsedCodexOptions()?.sandbox, "workspace-write")

        store.setLastUsedAntigravityOptions(AntigravityLaunchPrefs(skipPermissions: true))
        XCTAssertEqual(store.getLastUsedAntigravityOptions()?.skipPermissions, true)

        // A partial stored blob materializes Kotlin defaults on decode.
        defaults.set(#"{"model":"gpt"}"#, forKey: PreferencesStore.keyLastUsedCodexOptions)
        let partial = store.getLastUsedCodexOptions()
        XCTAssertEqual(partial?.model, "gpt")
        XCTAssertEqual(partial?.approval, "on-request")

        // A corrupt blob decodes to nil, not a crash.
        defaults.set("not-json", forKey: PreferencesStore.keyLastUsedClaudeOptions)
        XCTAssertNil(store.getLastUsedClaudeOptions())
    }

    func testOpenCodeOptionsRoundTripAndADamagedBlobNeverTurnsAutoApproveOn() {
        XCTAssertNil(store.getLastUsedOpenCodeOptions())

        store.setLastUsedOpenCodeOptions(OpenCodeLaunchPrefs(autoApprove: true, terminalUI: true))
        XCTAssertEqual(
            store.getLastUsedOpenCodeOptions(),
            OpenCodeLaunchPrefs(autoApprove: true, terminalUI: true)
        )
        XCTAssertNil(store.getLastUsedAntigravityOptions(), "its own key, no other agent's")

        defaults.set(#"{"terminalUI":true}"#, forKey: PreferencesStore.keyLastUsedOpenCodeOptions)
        XCTAssertEqual(
            store.getLastUsedOpenCodeOptions(),
            OpenCodeLaunchPrefs(autoApprove: false, terminalUI: true)
        )

        defaults.set(#"{"autoApprove":"yes"}"#, forKey: PreferencesStore.keyLastUsedOpenCodeOptions)
        XCTAssertNil(store.getLastUsedOpenCodeOptions())
    }

    func testCursorOptionsRoundTripAndADamagedBlobNeverTurnsForceOn() {
        XCTAssertNil(store.getLastUsedCursorOptions())

        store.setLastUsedCursorOptions(CursorLaunchPrefs(force: true, terminalUI: true))
        XCTAssertEqual(
            store.getLastUsedCursorOptions(),
            CursorLaunchPrefs(force: true, terminalUI: true)
        )
        XCTAssertNil(store.getLastUsedOpenCodeOptions(), "its own key, no other agent's")

        defaults.set(#"{"terminalUI":true}"#, forKey: PreferencesStore.keyLastUsedCursorOptions)
        XCTAssertEqual(
            store.getLastUsedCursorOptions(),
            CursorLaunchPrefs(force: false, terminalUI: true)
        )

        defaults.set(#"{"force":"yes"}"#, forKey: PreferencesStore.keyLastUsedCursorOptions)
        XCTAssertNil(store.getLastUsedCursorOptions())
    }

    func testJunieOptionsRoundTripAndADamagedBlobNeverTurnsBraveOn() {
        XCTAssertNil(store.getLastUsedJunieOptions())

        store.setLastUsedJunieOptions(JunieLaunchPrefs(planMode: true, brave: true, terminalUI: true))
        XCTAssertEqual(
            store.getLastUsedJunieOptions(),
            JunieLaunchPrefs(planMode: true, brave: true, terminalUI: true)
        )
        XCTAssertNil(store.getLastUsedCursorOptions(), "its own key, no other agent's")

        defaults.set(#"{"planMode":true}"#, forKey: PreferencesStore.keyLastUsedJunieOptions)
        XCTAssertEqual(
            store.getLastUsedJunieOptions(),
            JunieLaunchPrefs(planMode: true, brave: false, terminalUI: false)
        )

        defaults.set(#"{"brave":"yes"}"#, forKey: PreferencesStore.keyLastUsedJunieOptions)
        XCTAssertNil(store.getLastUsedJunieOptions())
    }

    func testCodexTerminalUIRoundTripsAndAnOlderBlobReadsAsOff() {
        store.setLastUsedCodexOptions(CodexLaunchPrefs(terminalUI: true))
        XCTAssertEqual(store.getLastUsedCodexOptions()?.terminalUI, true)

        defaults.set(#"{"sandbox":"read-only","fullAuto":true}"#, forKey: PreferencesStore.keyLastUsedCodexOptions)
        let older = store.getLastUsedCodexOptions()
        XCTAssertEqual(older?.sandbox, "read-only")
        XCTAssertEqual(older?.terminalUI, false)
    }

    func testRichAnswersKeepOneChoicePerAgentKind() {
        XCTAssertEqual(store.getLastUsedRichAnswers(), [:])

        store.setLastUsedRichAnswers(true, kind: "cursor")
        store.setLastUsedRichAnswers(true, kind: "pi")
        store.setLastUsedRichAnswers(false, kind: "pi")

        XCTAssertEqual(store.getLastUsedRichAnswers(), ["cursor": true, "pi": false])
    }

    func testRichAnswersSavedInTheClaudeCodeAndCodexBlobsOfAnOlderBuildAreKept() {
        defaults.set(#"{"effort":"medium","richAnswers":true}"#, forKey: PreferencesStore.keyLastUsedClaudeOptions)
        defaults.set(#"{"sandbox":"read-only","richAnswers":true}"#, forKey: PreferencesStore.keyLastUsedCodexOptions)
        XCTAssertEqual(store.getLastUsedRichAnswers(), ["claude": true, "codex": true])

        // A Codex launch of this build turns its own choice off. Rewriting the
        // blobs without the old field must not lose the Claude Code choice.
        store.setLastUsedRichAnswers(false, kind: "codex")
        store.setLastUsedCodexOptions(CodexLaunchPrefs(sandbox: "read-only"))
        store.setLastUsedClaudeOptions(ClaudeLaunchPrefs(effort: "medium"))

        XCTAssertEqual(store.getLastUsedRichAnswers(), ["claude": true, "codex": false])
    }

    func testRichAnswersReadADamagedBlobAsNoChoice() {
        defaults.set(#"{"richAnswers":"yes"}"#, forKey: PreferencesStore.keyLastUsedClaudeOptions)
        defaults.set("not-json", forKey: PreferencesStore.keyLastUsedRichAnswers)

        XCTAssertEqual(store.getLastUsedRichAnswers(), [:])
    }

    func testCodexBlobSavedWithRetiredUntrustedApprovalRestoresAsOnRequest() {
        defaults.set(
            #"{"sandbox":"read-only","approval":"untrusted","reasoningEffort":"medium"}"#,
            forKey: PreferencesStore.keyLastUsedCodexOptions
        )
        let restored = store.getLastUsedCodexOptions()
        XCTAssertEqual(restored?.approval, "on-request")
        XCTAssertEqual(restored?.sandbox, "read-only")
        XCTAssertEqual(restored?.reasoningEffort, "medium")
    }

    func testClaudeLaunchPrefsRoundTripSkipPermissionsAndNoMemory() {
        store.setLastUsedClaudeOptions(ClaudeLaunchPrefs(skipPermissions: true, noMemory: true))
        let saved = store.getLastUsedClaudeOptions()
        XCTAssertEqual(saved?.skipPermissions, true)
        XCTAssertEqual(saved?.noMemory, true)

        // A blob persisted before the toggle fields existed must decode and
        // materialize them false — not fail and reset every other pref.
        defaults.set(
            #"{"model":"opus","effort":"max","fastMode":true,"ultracode":false,"appendSystemPrompt":"sys"}"#,
            forKey: PreferencesStore.keyLastUsedClaudeOptions
        )
        let legacy = store.getLastUsedClaudeOptions()
        XCTAssertEqual(legacy?.model, "opus")
        XCTAssertEqual(legacy?.fastMode, true)
        XCTAssertEqual(legacy?.skipPermissions, false)
        XCTAssertEqual(legacy?.noMemory, false)
    }

    func testAutoScanBucketRoundTripsPlanModeAndStaysIsolatedFromClaude() {
        XCTAssertNil(store.getLastUsedAutoScanOptions())

        store.setLastUsedClaudeOptions(ClaudeLaunchPrefs(model: "sonnet", skipPermissions: false))
        store.setLastUsedAutoScanOptions(ClaudeLaunchPrefs(model: "opus", skipPermissions: true, planMode: true))

        let autoScan = store.getLastUsedAutoScanOptions()
        XCTAssertEqual(autoScan?.model, "opus")
        XCTAssertEqual(autoScan?.skipPermissions, true)
        XCTAssertEqual(autoScan?.planMode, true)

        let claude = store.getLastUsedClaudeOptions()
        XCTAssertEqual(claude?.model, "sonnet", "the two wizard modes never pre-fill each other")
        XCTAssertEqual(claude?.skipPermissions, false)
        XCTAssertEqual(claude?.planMode, false, "planMode is meaningful only in the Auto Scan bucket")

        // A blob persisted before planMode existed decodes it false rather than
        // failing and resetting the whole bucket.
        defaults.set(
            #"{"model":"haiku","effort":"low","skipPermissions":true}"#,
            forKey: PreferencesStore.keyLastUsedAutoScanOptions
        )
        let legacy = store.getLastUsedAutoScanOptions()
        XCTAssertEqual(legacy?.model, "haiku")
        XCTAssertEqual(legacy?.skipPermissions, true)
        XCTAssertEqual(legacy?.planMode, false)
    }

    func testClaudeLaunchPrefsFocusModeRoundTripsAndDefaultsOnForALegacyBlob() {
        store.setLastUsedClaudeOptions(ClaudeLaunchPrefs(focusMode: false))
        XCTAssertEqual(store.getLastUsedClaudeOptions()?.focusMode, false)

        defaults.set(
            #"{"model":"opus","effort":"max","debug":false}"#,
            forKey: PreferencesStore.keyLastUsedClaudeOptions
        )
        XCTAssertEqual(
            store.getLastUsedClaudeOptions()?.focusMode, true,
            "a blob saved before the toggle existed restores focus view"
        )
    }

    func testDynamicKeysUseDoubleColonSeparator() {
        XCTAssertEqual(PreferencesStore.linearLabelsKey(workspaceName: "p"), "linear_labels::p")
        XCTAssertEqual(PreferencesStore.linearStatesKey(workspaceName: "p"), "linear_states::p")
        XCTAssertEqual(PreferencesStore.recentCustomPathsKey(agentKey: "k"), "recent_custom_paths::k")
        XCTAssertEqual(PreferencesStore.attentionSeenKey(agentKey: "k"), "attention_seen::k")
    }

    func testAttentionSeenBucketsRoundTripPerAgentAndSurviveGarbage() {
        XCTAssertEqual(store.getAttentionSeen(agentKey: "a1"), AttentionSeenRecord())

        store.setAttentionSeen(
            agentKey: "a1",
            record: AttentionSeenRecord(baselined: true, seen: ["s1": "turn_finished|"])
        )
        let saved = store.getAttentionSeen(agentKey: "a1")
        XCTAssertEqual(saved.baselined, true)
        XCTAssertEqual(saved.seen, ["s1": "turn_finished|"])
        XCTAssertEqual(
            store.getAttentionSeen(agentKey: "a2"), AttentionSeenRecord(),
            "per-agent isolation"
        )

        defaults.set("not-json", forKey: PreferencesStore.attentionSeenKey(agentKey: "a1"))
        XCTAssertEqual(
            store.getAttentionSeen(agentKey: "a1"), AttentionSeenRecord(),
            "a corrupt blob decodes to an unseeded record, not a crash"
        )
    }

    func testRemoveAllAttentionSeenClearsEveryAgentAndNothingElse() {
        // Sign-out clears by prefix because the current agent key may already
        // be gone — that scan must not take unrelated preferences with it.
        store.setAttentionSeen(agentKey: "a1", record: AttentionSeenRecord(baselined: true))
        store.setAttentionSeen(agentKey: "a2", record: AttentionSeenRecord(baselined: true))
        store.setLastUsedWorkspaceName("proj")
        store.addRecentCustomPath(agentKey: "a1", path: "/one")

        store.removeAllAttentionSeen()

        XCTAssertEqual(store.getAttentionSeen(agentKey: "a1"), AttentionSeenRecord())
        XCTAssertEqual(store.getAttentionSeen(agentKey: "a2"), AttentionSeenRecord())
        XCTAssertEqual(store.getLastUsedWorkspaceName(), "proj")
        XCTAssertEqual(store.getRecentCustomPaths(agentKey: "a1"), ["/one"])
    }

    func testRemoveAllRecentCustomPathsClearsEveryAgentAndNothingElse() {
        // Sign-out clears by prefix because the current agent key may already
        // be gone — that scan must not take unrelated preferences with it.
        store.addRecentCustomPath(agentKey: "a1", path: "/srv/app")
        store.addRecentCustomPath(agentKey: "a2", path: "/home/alice/work")
        store.addRecentShortcutChord(kindKey: "claude", token: "ctrl+c")
        store.setAttentionSeen(agentKey: "a1", record: AttentionSeenRecord(baselined: true))
        store.setLastUsedWorkspaceName("proj")

        store.removeAllRecentCustomPaths()

        XCTAssertNil(
            defaults.dictionaryRepresentation()[PreferencesStore.recentCustomPathsKey(agentKey: "a1")],
            "the bucket is removed at key level, not parked as an empty blob"
        )
        XCTAssertNil(
            defaults.dictionaryRepresentation()[PreferencesStore.recentCustomPathsKey(agentKey: "a2")],
            "a bucket for an agent other than the current one goes too"
        )
        XCTAssertEqual(store.getRecentShortcutChords(kindKey: "claude"), ["ctrl+c"])
        XCTAssertEqual(store.getAttentionSeen(agentKey: "a1"), AttentionSeenRecord(baselined: true))
        XCTAssertEqual(store.getLastUsedWorkspaceName(), "proj")
    }

    func testRecentCustomPathsPrependDedupeAndCap() {
        for path in ["/one", "/two", "/three"] {
            store.addRecentCustomPath(agentKey: "claude", path: path)
        }
        XCTAssertEqual(store.getRecentCustomPaths(agentKey: "claude"), ["/three", "/two", "/one"])

        store.addRecentCustomPath(agentKey: "claude", path: "/one")
        XCTAssertEqual(
            store.getRecentCustomPaths(agentKey: "claude"),
            ["/one", "/three", "/two"],
            "re-adding moves to front without duplicating"
        )

        for path in ["/four", "/five", "/six"] {
            store.addRecentCustomPath(agentKey: "claude", path: path)
        }
        XCTAssertEqual(store.getRecentCustomPaths(agentKey: "claude").count, 5, "cap at 5")
        XCTAssertEqual(store.getRecentCustomPaths(agentKey: "claude").first, "/six")

        store.addRecentCustomPath(agentKey: "claude", path: "   ")
        XCTAssertEqual(store.getRecentCustomPaths(agentKey: "claude").count, 5, "blank paths ignored")

        XCTAssertEqual(store.getRecentCustomPaths(agentKey: "codex"), [], "per-agent isolation")
    }

    func testRecentShortcutChordsMRUOrderBumpAndCap() {
        XCTAssertEqual(
            PreferencesStore.recentShortcutChordsKey(kindKey: "claude"),
            "recent_shortcut_chords::claude"
        )

        for token in ["ctrl+a", "ctrl+b", "ctrl+c"] {
            store.addRecentShortcutChord(kindKey: "claude", token: token)
        }
        XCTAssertEqual(store.getRecentShortcutChords(kindKey: "claude"), ["ctrl+c", "ctrl+b", "ctrl+a"])

        store.addRecentShortcutChord(kindKey: "claude", token: "ctrl+a")
        XCTAssertEqual(
            store.getRecentShortcutChords(kindKey: "claude"),
            ["ctrl+a", "ctrl+c", "ctrl+b"],
            "re-sending a chord bumps it to the front without duplicating"
        )

        let tokens = "abcdefghijk".map { "ctrl+\($0)" }
        XCTAssertEqual(tokens.count, PreferencesStore.maxRecentShortcutChords + 1)
        for token in tokens {
            store.addRecentShortcutChord(kindKey: "shell", token: token)
        }
        let capped = store.getRecentShortcutChords(kindKey: "shell")
        XCTAssertEqual(capped.count, PreferencesStore.maxRecentShortcutChords, "cap at 10")
        XCTAssertEqual(
            capped, Array(tokens.dropFirst().reversed()),
            "the oldest chord falls off once the cap is exceeded"
        )
    }

    func testRecentShortcutChordsIgnoreBlanksIsolateBucketsAndSurviveGarbage() {
        store.addRecentShortcutChord(kindKey: "claude", token: "")
        store.addRecentShortcutChord(kindKey: "claude", token: "   ")
        XCTAssertEqual(store.getRecentShortcutChords(kindKey: "claude"), [], "blank tokens are ignored")

        store.addRecentShortcutChord(kindKey: "claude", token: "ctrl+x")
        store.addRecentShortcutChord(kindKey: "codex", token: "ctrl+y")
        XCTAssertEqual(store.getRecentShortcutChords(kindKey: "claude"), ["ctrl+x"])
        XCTAssertEqual(store.getRecentShortcutChords(kindKey: "codex"), ["ctrl+y"], "per-kind buckets are isolated")
        XCTAssertEqual(store.getRecentShortcutChords(kindKey: "auto_scan"), [], "untouched bucket reads empty")

        defaults.set("not-json", forKey: PreferencesStore.recentShortcutChordsKey(kindKey: "claude"))
        XCTAssertEqual(
            store.getRecentShortcutChords(kindKey: "claude"), [],
            "a corrupt blob decodes to empty, not a crash"
        )
    }

    func testTerminalDisplayModeDefaultsToStaticAndPersistsRawValue() {
        XCTAssertEqual(store.getTerminalDisplayMode(), .static, "unset default matches Android")

        store.setTerminalDisplayMode(.full)
        XCTAssertEqual(store.getTerminalDisplayMode(), .full)
        XCTAssertEqual(
            defaults.string(forKey: PreferencesStore.keyTerminalDisplayMode), "full",
            "persists the raw string, not an ordinal"
        )

        store.setTerminalDisplayMode(.static)
        XCTAssertEqual(store.getTerminalDisplayMode(), .static)
    }

    func testTerminalStaticColumnsDefaultRoundTripAndClampOnBothPaths() {
        XCTAssertEqual(store.getTerminalStaticColumns(), 120, "unset default")

        store.setTerminalStaticColumns(200)
        XCTAssertEqual(store.getTerminalStaticColumns(), 200, "in-range value round-trips")

        store.setTerminalStaticColumns(10)
        XCTAssertEqual(store.getTerminalStaticColumns(), 60, "write path clamps below-min up to 60")

        store.setTerminalStaticColumns(5000)
        XCTAssertEqual(store.getTerminalStaticColumns(), 240, "write path clamps above-max down to 240")

        defaults.set(9999, forKey: PreferencesStore.keyTerminalStaticColumns)
        XCTAssertEqual(store.getTerminalStaticColumns(), 240, "read path clamps a raw out-of-range stored value")
    }

    func testChatFocusViewIsOnUntilTurnedOffAndSurvivesRelaunch() {
        XCTAssertTrue(store.isChatFocusView(), "an absent key must read as on")

        store.setChatFocusView(false)

        XCTAssertFalse(store.isChatFocusView())
        XCTAssertFalse(PreferencesStore(defaults: defaults).isChatFocusView())
        XCTAssertEqual(
            defaults.object(forKey: "chat_focus_view") as? Bool,
            false,
            "the key stays byte-identical to Android's DataStore key"
        )

        store.setChatFocusView(true)

        XCTAssertTrue(store.isChatFocusView())
    }

    func testReviewPromptCountersCountUpAndARequestStampsTheTimeAndResetsTheGoodSessions() {
        store.incrementReviewLaunchCount()
        store.incrementReviewLaunchCount()

        XCTAssertEqual(
            store.incrementReviewGoodSessions(),
            ReviewPromptState(launchCount: 2, goodSessions: 1, lastRequestedAt: nil),
            "absent keys read as zero and no stamp on a fresh install"
        )
        XCTAssertEqual(store.incrementReviewGoodSessions().goodSessions, 2)

        let stamp = Date(timeIntervalSince1970: 1_793_275_200)
        store.markReviewRequested(at: stamp)

        XCTAssertEqual(
            store.incrementReviewGoodSessions(),
            ReviewPromptState(launchCount: 2, goodSessions: 1, lastRequestedAt: stamp)
        )
        XCTAssertEqual(
            defaults.integer(forKey: "review_prompt_launch_count"),
            2,
            "the keys stay byte-identical to Android's DataStore keys"
        )
        XCTAssertEqual(defaults.integer(forKey: "review_prompt_good_sessions"), 1)
        XCTAssertNotNil(defaults.object(forKey: "review_prompt_last_requested_at"))
    }
}
