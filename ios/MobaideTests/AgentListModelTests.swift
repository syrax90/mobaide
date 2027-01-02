import XCTest
@testable import Mobaide

@MainActor
final class AgentListModelTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private nonisolated static let fixedNow = Date(timeIntervalSince1970: 1000)

    private func payload(exp: Int64, relay: String = "https://relay.example.com", fp: String = "fp-1", nonce: String = "nonce-1") -> String {
        "MOBA1|\(relay)|\(nonce)|\(fp)|\(exp)"
    }

    private func claimResponse(id: String, wsDelivered: Bool) -> String {
        #"{"agent_id":"\#(id)","agent_friendly_name":"Agent \#(id)","ws_delivered":\#(wsDelivered)}"#
    }

    private func agentsJSON(id: String, online: Bool) -> String {
        #"[{"agent_id":"\#(id)","name":"Agent \#(id)","online":\#(online),"created_at":"t"}]"#
    }

    private func isSuccess(_ state: QrPairingState) -> Bool {
        if case .success = state { return true }
        return false
    }

    private func isError(_ state: QrPairingState) -> Bool {
        if case .error = state { return true }
        return false
    }

    private func isWaitTimedOut(_ state: QrPairingState) -> Bool {
        if case .waitTimedOut = state { return true }
        return false
    }

    /// `GET /api/agents` calls recorded so far: the claim's own refresh, the
    /// watcher's pre-loop refresh and every defensive poll.
    private var agentListFetches: Int {
        StubURLProtocol.requests.filter { $0.httpMethod == "GET" && $0.url?.path == "/api/agents" }.count
    }

    /// Advance the parked watcher by `count` 1 s ticks. Each waits for the
    /// loop to reach its next `sleep` first — a `tick()` fired before the
    /// loop parks resumes nothing and is silently lost.
    private func tick(_ sleeper: ManualSleeper, times count: Int) async {
        for _ in 0..<count {
            await waitUntil { sleeper.isWaiting }
            sleeper.tick()
        }
    }

    // MARK: - Scan → expiry → TOFU

    func testScanValidGoesToConfirming() {
        let model = AgentHarness().makeAgentListModel(now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        guard case .confirming(let parsed) = model.qrPairing else {
            return XCTFail("expected confirming, got \(model.qrPairing)")
        }
        XCTAssertEqual(parsed.nonce, "nonce-1")
    }

    func testScanTofuMismatchGoesToError() {
        let harness = AgentHarness()
        harness.trustKeyPinning.setPinned(relayUrl: "https://relay.example.com", fingerprint: "fp-OLD")
        let model = harness.makeAgentListModel(now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000, fp: "fp-NEW"))
        guard case .error(let message) = model.qrPairing else {
            return XCTFail("expected error")
        }
        XCTAssertTrue(message.contains("Trust key changed"))
    }

    // MARK: - Claim

    func testClaim410GoesToError() async {
        let model = AgentHarness().makeAgentListModel(now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 410, body: "gone")
        model.confirmClaim()
        await waitUntil { self.isError(model.qrPairing) }
        guard case .error(let message) = model.qrPairing else {
            return XCTFail("expected error")
        }
        XCTAssertTrue(message.contains("consumed or expired"))
    }

    // MARK: - Waiting-for-online watcher

    func testRestBeatsWs() async {
        let sleeper = ManualSleeper()
        let model = AgentHarness().makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // claim refresh → offline (seed fails)
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))   // watcher pre-loop refresh → online
        model.confirmClaim()
        await waitUntil { sleeper.durations.count >= 1 }  // watcher reached first tick (pre-loop refresh done)
        sleeper.release()
        await waitUntil { self.isSuccess(model.qrPairing) }
        XCTAssertTrue(isSuccess(model.qrPairing))
    }

    func testWsBeatsRest() async {
        let sleeper = ManualSleeper()
        let harness = AgentHarness()
        let model = harness.makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: true))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // claim refresh → offline
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // watcher pre-loop refresh → offline
        model.confirmClaim()
        await waitUntil { sleeper.durations.count >= 1 }
        await harness.agentRepository.updateAgentOnline(agentId: "a1", online: true, protocolVersion: nil)  // WS push wins
        sleeper.release()
        await waitUntil { self.isSuccess(model.qrPairing) }
        XCTAssertTrue(isSuccess(model.qrPairing))
    }

    func testTimeoutGoesToWaitTimedOutNotError() async {
        // The claim landed and the agent stays paired; running out the budget
        // is "not online yet", never `.error`. The 5 s polls read the empty
        // stub (`{}`), fail to decode and are swallowed — the agent stays offline.
        let sleeper = ManualSleeper()
        let model = AgentHarness().makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // claim refresh
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // pre-loop refresh
        model.confirmClaim()
        await waitUntil { sleeper.durations.count >= 1 }
        sleeper.release()  // all 60 ticks run; never online
        await waitUntil { self.isWaitTimedOut(model.qrPairing) || self.isError(model.qrPairing) }
        XCTAssertEqual(
            model.qrPairing,
            .waitTimedOut(agentId: "a1", friendlyName: "Agent a1", wsDeliveredAtClaim: false)
        )
    }

    func testDefensivePollRecoversWhenPushNeverArrives() async {
        let sleeper = ManualSleeper()
        let model = AgentHarness().makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: true))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // claim refresh
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // pre-loop refresh
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))   // 5 s poll
        model.confirmClaim()

        await tick(sleeper, times: 4)
        await waitUntil { sleeper.isWaiting }  // tick 4 judged offline and parked again
        XCTAssertEqual(agentListFetches, 2, "no poll before the 5 s mark")
        guard case .waitingForOnline(_, _, let elapsed, _) = model.qrPairing else {
            return XCTFail("expected waitingForOnline, got \(model.qrPairing)")
        }
        XCTAssertEqual(elapsed, 4)

        await tick(sleeper, times: 1)
        await waitUntil { self.isSuccess(model.qrPairing) }

        XCTAssertEqual(model.qrPairing, .success(agentId: "a1", friendlyName: "Agent a1"))
        XCTAssertEqual(agentListFetches, 3, "exactly one poll, at the 5 s mark")
    }

    func testFinalRefetchAtDeadlineWins() async {
        let sleeper = ManualSleeper()
        let model = AgentHarness().makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // claim refresh
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))  // pre-loop refresh
        for _ in 0..<11 {  // polls at 5 s … 55 s
            StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        }
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))  // the 60 s deadline poll
        model.confirmClaim()
        await waitUntil { sleeper.durations.count >= 1 }
        sleeper.release()
        await waitUntil { self.isSuccess(model.qrPairing) || self.isWaitTimedOut(model.qrPairing) }

        XCTAssertEqual(model.qrPairing, .success(agentId: "a1", friendlyName: "Agent a1"))
        XCTAssertEqual(agentListFetches, 14)
    }

    func testKeepWaitingRestartsWatcher() async {
        let sleeper = ManualSleeper()
        let model = AgentHarness().makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        model.confirmClaim()
        await waitUntil { sleeper.durations.count >= 1 }
        sleeper.release()
        await waitUntil { self.isWaitTimedOut(model.qrPairing) }
        let fetchesBeforeRestart = agentListFetches

        // The released sleeper resolves every later sleep instantly, so the
        // restarted loop reaches its first check as soon as its own pre-loop
        // refresh — which now reads the agent online — lands.
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        model.keepWaiting()

        XCTAssertEqual(
            model.qrPairing,
            .waitingForOnline(agentId: "a1", friendlyName: "Agent a1", elapsedSeconds: 0, wsDeliveredAtClaim: false)
        )
        XCTAssertNotNil(model.watcherTask, "keepWaiting re-arms the watcher")
        await waitUntil { self.isSuccess(model.qrPairing) }
        XCTAssertEqual(model.qrPairing, .success(agentId: "a1", friendlyName: "Agent a1"))
        XCTAssertEqual(agentListFetches, fetchesBeforeRestart + 1, "one fresh pre-loop refresh")
    }

    func testWatcherCancelsCleanlyOnDismiss() async {
        let sleeper = ManualSleeper()
        let model = AgentHarness().makeAgentListModel(sleeper: sleeper, now: { Self.fixedNow })
        model.onScanResult(payload(exp: 5000))
        StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: false))
        model.confirmClaim()
        await waitUntil { sleeper.durations.count >= 1 }  // watcher blocked on first tick

        let task = model.watcherTask
        model.dismissPairing()  // cancels the watcher
        await task?.value       // deterministically wait for it to unwind

        XCTAssertEqual(model.qrPairing, .idle)
        XCTAssertTrue(model.watcherCancellationObserved)
    }

    // MARK: - Helpers for connect/remove

    private func agent(
        id: String, name: String = "Agent", online: Bool = false, version: Int? = nil, takesUninstallOrder: Bool = false
    ) -> AgentSummaryResponse {
        AgentSummaryResponse(
            agent_id: id, name: name, online: online, created_at: "t", last_seen_at: nil,
            supports_uninstall_order: takesUninstallOrder, agent_protocol_version: version
        )
    }

    private func mobileTokensJSON(access: String = "relay-at", refresh: String = "relay-rt") -> String {
        #"{"access_token":"\#(access)","refresh_token":"\#(refresh)","token_type":"bearer"}"#
    }

    // MARK: - Connect (relay)

    func testConnectPersistsRelayCredentialsAndNavigates() async {
        let harness = AgentHarness()
        let model = harness.makeAgentListModel()
        StubURLProtocol.enqueue(status: 200, body: mobileTokensJSON())

        model.connect(agent(id: "a1", name: "Prod Box"))
        await waitUntil { model.connectedAgentId == "a1" }

        XCTAssertEqual(model.connectedAgentId, "a1")
        XCTAssertFalse(model.isConnecting)
        XCTAssertEqual(harness.router.path, [.sessionList])
        XCTAssertEqual(harness.session.tokenStore.getAgentId(), "a1")
        XCTAssertEqual(harness.session.tokenStore.getAccessToken(), "relay-at")

        let profiles = harness.connectionStore.listProfiles()
        XCTAssertEqual(profiles.count, 1)
        XCTAssertEqual(profiles.first?.mode, "relay")
        XCTAssertEqual(profiles.first?.agentId, "a1")
        XCTAssertEqual(profiles.first?.label, "Agent: Prod Box")
    }

    func testConnectAlreadyConnectedNavigatesWithoutNetwork() {
        let harness = AgentHarness()
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a1", pairingId: "a1",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        let model = harness.makeAgentListModel()
        XCTAssertEqual(model.connectedAgentId, "a1")

        model.connect(agent(id: "a1"))

        XCTAssertEqual(harness.router.path, [.sessionList])
        XCTAssertTrue(StubURLProtocol.requests.isEmpty, "already-connected shortcut makes no network call")
    }

    func testConnectStaleSnapshotDoesNotShortCircuitAfterASwitchBehindTheModel() async {
        let harness = AgentHarness()
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a1", pairingId: "a1",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        let model = harness.makeAgentListModel()
        XCTAssertEqual(model.connectedAgentId, "a1")

        // A tapped notification switched agents behind this model.
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a2", pairingId: "a2",
            deviceId: "d", accessToken: "at2", refreshToken: "rt2"
        )
        StubURLProtocol.enqueue(status: 200, body: mobileTokensJSON())

        model.connect(agent(id: "a1", name: "Prod Box"))
        // The token store is written inside the connect call; the model and
        // router change only after it returns, so wait for the last of them.
        await waitUntil { harness.router.path == [.sessionList] }

        XCTAssertEqual(
            StubURLProtocol.requests.count, 1,
            "a stale snapshot must not skip the connect and land on another agent's session list"
        )
        XCTAssertEqual(harness.session.tokenStore.getAgentId(), "a1")
        XCTAssertEqual(model.connectedAgentId, "a1")
        XCTAssertEqual(harness.router.path, [.sessionList])
    }

    func testConnectShortCircuitsForAnAgentConnectedBehindTheModel() async {
        let harness = AgentHarness()
        let model = harness.makeAgentListModel()
        XCTAssertNil(model.connectedAgentId)

        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a2", pairingId: "a2",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        model.connect(agent(id: "a2"))

        XCTAssertFalse(model.isConnecting, "the agent already connected must not be torn down and reconnected")
        XCTAssertEqual(model.connectedAgentId, "a2")
        XCTAssertEqual(harness.router.path, [.sessionList])
        await waitUntil(timeout: .milliseconds(200)) { false }
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testConnectFailureSurfacesMessageAndDoesNotNavigate() async {
        let harness = AgentHarness()
        let model = harness.makeAgentListModel()
        StubURLProtocol.enqueue(status: 500, body: "boom")

        model.connect(agent(id: "a1"))
        await waitUntil { model.message != nil }

        XCTAssertTrue(model.message?.contains("Failed to connect") == true)
        XCTAssertNil(model.connectedAgentId)
        XCTAssertTrue(harness.router.path.isEmpty)
        XCTAssertFalse(model.isConnecting)
    }

    func testOpenSettingsForTheConnectedAgentNavigatesWithoutNetwork() {
        let harness = AgentHarness()
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a1", pairingId: "a1",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        let model = harness.makeAgentListModel()

        model.openSettings(agent(id: "a1"))

        XCTAssertEqual(harness.router.path, [.agentSettings])
        XCTAssertTrue(StubURLProtocol.requests.isEmpty, "already-connected shortcut makes no network call")
    }

    func testOpenSettingsForAnotherAgentConnectsItFirst() async {
        let harness = AgentHarness()
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a1", pairingId: "a1",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        let model = harness.makeAgentListModel()
        StubURLProtocol.enqueue(status: 200, body: mobileTokensJSON())

        model.openSettings(agent(id: "a2", name: "Other Box"))
        await waitUntil { harness.router.path == [.agentSettings] }

        XCTAssertEqual(
            harness.session.tokenStore.getAgentId(), "a2",
            "a token for a1 cannot reach a2's settings; a2 must be connected first"
        )
        XCTAssertEqual(model.connectedAgentId, "a2")
        XCTAssertEqual(harness.router.path, [.agentSettings])
    }

    func testOpenSettingsFailureDoesNotNavigate() async {
        let harness = AgentHarness()
        let model = harness.makeAgentListModel()
        StubURLProtocol.enqueue(status: 500, body: "boom")

        model.openSettings(agent(id: "a1"))
        await waitUntil { model.message != nil }

        XCTAssertTrue(harness.router.path.isEmpty)
        XCTAssertNil(model.connectedAgentId)
    }

    // MARK: - Pairing entry points

    func testThePasteBoxAndPairAgainOpenTheSameSheet() {
        let model = AgentHarness().makeAgentListModel()

        model.startPaste()
        XCTAssertTrue(model.pairingSheetPresented)
        XCTAssertTrue(model.pasteFirst)
        XCTAssertNil(model.intro)

        model.dismissPairing()
        XCTAssertFalse(model.pasteFirst)

        let desk = agent(id: "a1", name: "Desk")
        model.startPairAgain(desk)
        XCTAssertTrue(model.pairingSheetPresented)
        XCTAssertEqual(model.intro, .pairAgain(desk))
        XCTAssertEqual(AgentRemovalCopy.pairAgainCommand, "mobaide-agent re-pair")

        model.continueToScanner()
        XCTAssertNil(model.intro)
        XCTAssertTrue(model.pairingSheetPresented)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty, "no code and no token is asked from the relay")
    }

    /// A version 1 code puts the computer into the account and pins nothing.
    /// The result says that this device has no access yet, with the ways in
    /// unless the computer must update first.
    func testAVersion1CodeEndsWithoutAccessAndOffersTheWaysIn() async throws {
        for (version, message, waysIn) in [
            (9, SecureChannelCopy.pairedSecureNext, true),
            (7, SecureChannelCopy.updateComputer, false),
        ] {
            StubURLProtocol.reset()
            let harness = AgentHarness()
            let status = try pinnedStatus(harness, agentIds: [])
            let model = harness.makeAgentListModel(secureChannelStatus: status, now: { Self.fixedNow })
            model.onScanResult(payload(exp: 5000))
            StubURLProtocol.enqueue(status: 200, body: claimResponse(id: "a1", wsDelivered: true))
            StubURLProtocol.enqueue(status: 200, body: """
                [{"agent_id":"a1","name":"Agent a1","online":true,"created_at":"t","agent_protocol_version":\(version)}]
                """)

            model.confirmClaim()
            await waitUntil { !model.qrPairing.isClaiming }

            XCTAssertEqual(
                model.qrPairing,
                .notSecured(
                    friendlyName: "Agent a1", message: SecureChannelCopy.pairedNotEnrolled(message), waysIn: waysIn
                )
            )
        }
    }

    // MARK: - Remove

    /// A status whose signed-in account has a pin for each of `agentIds`.
    private func pinnedStatus(_ harness: AgentHarness, agentIds: [String]) throws -> SecureChannelStatus {
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        for agentId in agentIds {
            try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: "u1", agentId: agentId, replacing: false)
        }
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        status.refresh()
        return status
    }

    /// The uninstall orders that the model sent; each waits for `answer`.
    private actor UninstallOrders {
        private(set) var agentIds: [String] = []
        private var waiting: CheckedContinuation<Void, any Error>?

        func take(_ agentId: String) async throws {
            agentIds.append(agentId)
            try await withCheckedThrowingContinuation { waiting = $0 }
        }

        func answer(_ result: Result<Void, any Error>) {
            waiting?.resume(with: result)
            waiting = nil
        }

        var isWaiting: Bool { waiting != nil }
    }

    private func waitForOrder(_ orders: UninstallOrders, file: StaticString = #filePath, line: UInt = #line) async {
        let deadline = ContinuousClock.now.advanced(by: .seconds(5))
        while await !orders.isWaiting {
            guard ContinuousClock.now < deadline else { return XCTFail("no uninstall order", file: file, line: line) }
            try? await Task.sleep(for: .milliseconds(2))
        }
    }

    func testRemovingTheConnectedAgentDisconnectsFirst() async {
        let harness = AgentHarness()
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a1", pairingId: "a1",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        await harness.session.sessionManager.markAgentConnected()
        let model = harness.makeAgentListModel()
        XCTAssertEqual(model.connectedAgentId, "a1")

        model.startRemove(agent(id: "a1"))
        XCTAssertEqual(model.removal, AgentRemoval(agentId: "a1", agentName: "Agent", canUninstall: false))
        StubURLProtocol.enqueue(status: 204, body: "")
        StubURLProtocol.enqueue(status: 200, body: "[]")
        model.confirmRemove(uninstall: false)
        await waitUntil { model.removal == nil }

        XCTAssertNil(model.connectedAgentId, "connected agent cleared on removal")
        let state = await harness.session.sessionManager.currentAuthState
        XCTAssertEqual(state, .userOnly, "removing the connected agent disconnects the session first")
        XCTAssertEqual(StubURLProtocol.requests.first?.httpMethod, "DELETE")
    }

    func testRemovingAnotherAgentKeepsTheConnection() async {
        let harness = AgentHarness()
        harness.session.tokenStore.saveRelayCredentials(
            serverUrl: "https://central.example.com", agentId: "a1", pairingId: "a1",
            deviceId: "d", accessToken: "at", refreshToken: "rt"
        )
        await harness.session.sessionManager.markAgentConnected()
        let model = harness.makeAgentListModel()

        model.startRemove(agent(id: "a2"))
        StubURLProtocol.enqueue(status: 204, body: "")
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1", online: true))
        model.confirmRemove(uninstall: false)
        await waitUntil { model.removal == nil }

        XCTAssertEqual(StubURLProtocol.requests.first?.url?.absoluteString, "https://central.example.com/api/agents/a2")
        XCTAssertEqual(model.connectedAgentId, "a1", "removing a different agent leaves the connection intact")
        let state = await harness.session.sessionManager.currentAuthState
        XCTAssertEqual(state, .fullyConnected)
    }

    /// The uninstall is offered only for an online computer that takes the
    /// order and that this device has a pin for. In every other case the
    /// account removal alone is left, also when the caller asks for more.
    func testTheUninstallIsOfferedOnlyToAnEnrolledDeviceOfAnOnlineComputerThatTakesTheOrder() async throws {
        let harness = AgentHarness()
        let status = try pinnedStatus(harness, agentIds: ["a1"])
        let orders = UninstallOrders()
        let model = harness.makeAgentListModel(
            secureChannelStatus: status, orderUninstall: { try await orders.take($0) }
        )
        let cases: [(agent: AgentSummaryResponse, offered: Bool)] = [
            (agent(id: "a1", online: true, version: 9, takesUninstallOrder: true), true),
            (agent(id: "a1", online: false, version: 9, takesUninstallOrder: true), false),
            (agent(id: "a1", online: true, version: 9, takesUninstallOrder: false), false),
            (agent(id: "a2", online: true, version: 9, takesUninstallOrder: true), false),
        ]
        for (agent, offered) in cases {
            model.startRemove(agent)
            XCTAssertEqual(model.removal?.canUninstall, offered, "\(agent)")
        }

        StubURLProtocol.enqueue(status: 204, body: "")
        StubURLProtocol.enqueue(status: 200, body: "[]")
        model.confirmRemove(uninstall: true)
        await waitUntil { model.removal == nil }

        let sent = await orders.agentIds
        XCTAssertEqual(sent, [])
        XCTAssertEqual(StubURLProtocol.requests.first?.url?.absoluteString, "https://central.example.com/api/agents/a2")
        XCTAssertEqual(AgentRemovalCopy.uninstallCommand, "mobaide-agent uninstall")
    }

    /// The question can stay open while its computer goes offline or leaves the
    /// list. It then offers the account removal alone, keeps the reason of a
    /// failed order, and offers the uninstall again when the computer is back.
    func testTheOpenRemovalQuestionOffersTheUninstallOnlyWhileTheComputerIsOnline() {
        let failed = AgentRemoval(agentId: "a1", agentName: "Desk", canUninstall: true, error: "not confirmed")
        let accountOnly = AgentRemoval(agentId: "a1", agentName: "Desk", canUninstall: false, error: "not confirmed")

        XCTAssertEqual(failed.against([agent(id: "a2", online: false), agent(id: "a1", online: true)]), failed)
        XCTAssertEqual(failed.against([agent(id: "a2", online: true), agent(id: "a1", online: false)]), accountOnly)
        XCTAssertEqual(failed.against([agent(id: "a2", online: true)]), accountOnly)
        XCTAssertEqual(
            accountOnly.against([agent(id: "a1", online: true)]), accountOnly,
            "a computer that is online does not make an uninstall possible that this device cannot order"
        )
    }

    /// A computer that took the order goes offline before the account removal
    /// ends: the text of the running uninstall must not change under it.
    func testARemovalThatRunsKeepsWhatWasAskedWhenTheComputerGoesOffline() {
        let running = AgentRemoval(agentId: "a1", agentName: "Desk", canUninstall: true, working: true)

        XCTAssertEqual(running.against([agent(id: "a1", online: false)]), running)
        XCTAssertEqual(running.against([]), running)
    }

    /// The computer gets its order first. Only after it took the order does
    /// the relay get the account removal, without an uninstall of its own.
    func testTheAccountRemovalGoesOutOnlyAfterTheComputerTookTheUninstallOrder() async throws {
        let harness = AgentHarness()
        let orders = UninstallOrders()
        let model = harness.makeAgentListModel(
            secureChannelStatus: try pinnedStatus(harness, agentIds: ["a2"]),
            orderUninstall: { try await orders.take($0) }
        )
        StubURLProtocol.enqueue(status: 204, body: "")
        StubURLProtocol.enqueue(status: 200, body: "[]")

        model.startRemove(agent(id: "a2", name: "Workstation", online: true, version: 9, takesUninstallOrder: true))
        model.confirmRemove(uninstall: true)
        await waitForOrder(orders)
        model.dismissRemove()

        XCTAssertEqual(model.removal?.working, true, "the dialog stays until the computer answered")
        XCTAssertTrue(StubURLProtocol.requests.isEmpty, "nothing leaves the account before the answer")

        await orders.answer(.success(()))
        await waitUntil { model.removal == nil }

        let sent = await orders.agentIds
        XCTAssertEqual(sent, ["a2"])
        let delete = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertEqual(delete.httpMethod, "DELETE")
        XCTAssertEqual(delete.url?.absoluteString, "https://central.example.com/api/agents/a2")
        XCTAssertEqual(model.message, "“Workstation” is uninstalling Mobaide.")
    }

    /// A refusal says that nothing was uninstalled. Without an answer the
    /// computer may have taken the order, so the text does not say that. In
    /// both cases the agent stays in the account.
    func testAFailedUninstallOrderRemovesNothingAndSaysSo() async throws {
        let refused = "Mobaide was not uninstalled, and nothing was removed: “Desk” is still in your account. "
        let unconfirmed = "The computer did not confirm the uninstall, so “Desk” is still in your account. "
            + "If it stays offline, remove it here."
        let failures: [(error: any Error, text: String)] = [
            (
                APIError(code: 409, errorBody: #"{"detail":"not_installed"}"#),
                refused + "Mobaide runs there without an installation."
            ),
            (APIError(code: 404, errorBody: #"{"detail":"Not Found"}"#), refused + "Update Mobaide on this computer."),
            (APIError(code: 403, errorBody: #"{"detail":"some_wire_code"}"#), refused + "The computer refused the order."),
            (APIError(code: 500, errorBody: #"{"detail":"The disk is full"}"#), refused + "The disk is full."),
            (APIError(code: 503, errorBody: SecureRequestChannel.unavailableBody), unconfirmed),
            (APIError(code: 504, errorBody: #"{"detail":"No answer"}"#), unconfirmed),
            (URLError(.networkConnectionLost), unconfirmed),
            (SecureDeviceOrders.CallError.notSecured, unconfirmed),
        ]
        for (error, text) in failures {
            StubURLProtocol.reset()
            let harness = AgentHarness()
            let orders = UninstallOrders()
            let model = harness.makeAgentListModel(
                secureChannelStatus: try pinnedStatus(harness, agentIds: ["a2"]),
                orderUninstall: { try await orders.take($0) }
            )

            model.startRemove(agent(id: "a2", name: "Desk", online: true, version: 9, takesUninstallOrder: true))
            model.confirmRemove(uninstall: true)
            await waitForOrder(orders)
            await orders.answer(.failure(error))
            await waitUntil { model.removal?.error != nil }

            XCTAssertEqual(model.removal?.error, text)
            XCTAssertEqual(model.removal?.working, false)
            XCTAssertNil(model.message)
            XCTAssertTrue(StubURLProtocol.requests.isEmpty, text)
        }
    }

    /// The computer is uninstalling, but the relay did not take the removal.
    func testAnAccountRemovalThatFailsAfterTheUninstallAsksToRemoveItAgain() async throws {
        let harness = AgentHarness()
        let orders = UninstallOrders()
        let model = harness.makeAgentListModel(
            secureChannelStatus: try pinnedStatus(harness, agentIds: ["a2"]),
            orderUninstall: { try await orders.take($0) }
        )
        StubURLProtocol.enqueue(status: 500, body: "boom")

        model.startRemove(agent(id: "a2", name: "Desk", online: true, version: 9, takesUninstallOrder: true))
        model.confirmRemove(uninstall: true)
        await waitForOrder(orders)
        await orders.answer(.success(()))
        await waitUntil { model.message != nil }

        XCTAssertEqual(model.message, "“Desk” is uninstalling Mobaide, but it is still in your account. Remove it again.")
    }
}
