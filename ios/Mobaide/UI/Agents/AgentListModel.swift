import Foundation
import Observation

/// The question before an agent is removed from the account.
struct AgentRemoval: Identifiable, Equatable {
    let agentId: String
    let agentName: String
    /// This device can order the computer to uninstall Mobaide first.
    var canUninstall: Bool
    /// The computer has not answered the uninstall order yet, or the account
    /// removal runs.
    var working = false
    /// Why the computer did not take the uninstall order: nothing was removed.
    var error: String?
    var id: String { agentId }

    /// The question as the sheet shows it now: a computer that went offline
    /// takes no order, so the sheet offers the account removal alone. A
    /// removal that runs keeps what was asked.
    func against(_ agents: [AgentSummaryResponse]) -> AgentRemoval {
        guard !working, !agents.contains(where: { $0.agent_id == agentId && $0.online }) else { return self }
        var offline = self
        offline.canUninstall = false
        return offline
    }
}

/// What the pairing sheet shows before its scanner.
enum PairingIntro: Equatable {
    /// "Secure this computer". nil: no computer is named.
    case secure(AgentSummaryResponse?)
    /// "Pair again": the command that makes a new code at the computer.
    case pairAgain(AgentSummaryResponse)
}

/// Agents list + QR-pairing + connect/remove state (Android
/// `AgentListViewModel`). The list is push-driven via `AgentRepository`
/// (REST refreshes + `agent.status_changed`); pairing runs the
/// `QrPairingState` machine and a ≤60 s watcher polling the same cache, so
/// whichever of REST/WS flips the new agent online first wins.
@MainActor
@Observable
final class AgentListModel {
    static let waitForOnlineTimeoutSeconds = 60
    /// How often the waiting-for-online watcher re-reads `GET /api/agents`.
    /// The `agent.status_changed` push stays primary; this bounded resync
    /// (≤12 requests over the 60 s window, web's `DEFENSIVE_REFETCH_MS`
    /// cadence) recovers a lost push — user socket down or reconnecting when
    /// the relay emitted it, an event for an agent not yet cached, or a
    /// whole-list refresh overwriting the flag it had just set. The relay
    /// computes `online` from its live routing table, so the poll is
    /// authoritative.
    static let defensiveRefetchSeconds = 5

    private(set) var agents: [AgentSummaryResponse] = []
    private(set) var connectedAgentId: String?
    private(set) var isConnecting = false

    var qrPairing: QrPairingState = .idle
    /// Drives the single pairing sheet whose content swaps scanner → flow as
    /// `qrPairing` advances (avoids a dismiss-then-present sheet glitch).
    var pairingSheetPresented = false

    /// The remove dialog; nil while it is closed.
    private(set) var removal: AgentRemoval?
    var showInstallSheet = false

    var message: String?

    private(set) var intro: PairingIntro?
    /// The user asked for the paste box, so it takes the focus.
    private(set) var pasteFirst = false

    /// The pairing sheet shows the approval of another device: a scanned or
    /// pasted approval code.
    private(set) var deviceApproval: DeviceApprovalModel?
    /// The pairing sheet shows this device's own approval code, from
    /// "Approve from another device".
    private(set) var deviceLink: DeviceLinkModel?
    /// A pairing code pinned a new computer, and the account has other
    /// devices: the pairing result says that each needs an approval.
    private(set) var otherDevicesNeedApproval = false

    /// The agent key and the one-time secret of a scanned version 2 code. In
    /// memory only, and only until the flow that scanned it ends.
    private struct PendingSecret {
        let agentKey: Data
        let pairingSecret: String
        /// The code paired a new computer; else it enrols with a paired one.
        let afterPairing: Bool
    }

    @ObservationIgnored private var pendingSecret: PendingSecret?
    @ObservationIgnored private var enrolTask: Task<Void, Never>?
    @ObservationIgnored private var otherDevicesTask: Task<Void, Never>?

    /// Set when the watcher unwinds via cancellation — asserted by tests to
    /// prove clean teardown (no leaked task/continuation).
    private(set) var watcherCancellationObserved = false
    var watcherTask: Task<Void, Never>?

    private let agentRepository: AgentRepository
    private let authRepository: AuthRepository
    private let trustKeyPinning: TrustKeyPinning
    private let deviceIdentityStore: DeviceIdentityStore
    private let tokenStore: TokenStore
    private let router: Router
    private let secureEnrolment: SecureEnrolment?
    private let secureChannelStatus: SecureChannelStatus?
    /// Sends the uninstall order on the computer's secure channel. It throws
    /// unless the computer takes the order.
    private let orderUninstall: (@Sendable (_ agentId: String) async throws -> Void)?
    private let makeDeviceApproval: (@MainActor () -> DeviceApprovalModel)?
    private let makeDeviceLink: (@MainActor () -> DeviceLinkModel)?
    /// `GET /api/devices` of the account, for the pairing result.
    private let listAccountDevices: (@Sendable () async throws -> [DeviceResponse])?
    private let autoResumeClaim: AutoResumeClaim?
    private let relayServerURL: String
    private let sleeper: any Sleeper
    private let now: @Sendable () -> Date

    init(
        agentRepository: AgentRepository,
        authRepository: AuthRepository,
        trustKeyPinning: TrustKeyPinning,
        deviceIdentityStore: DeviceIdentityStore,
        tokenStore: TokenStore,
        router: Router,
        secureEnrolment: SecureEnrolment? = nil,
        secureChannelStatus: SecureChannelStatus? = nil,
        orderUninstall: (@Sendable (_ agentId: String) async throws -> Void)? = nil,
        makeDeviceApproval: (@MainActor () -> DeviceApprovalModel)? = nil,
        makeDeviceLink: (@MainActor () -> DeviceLinkModel)? = nil,
        listAccountDevices: (@Sendable () async throws -> [DeviceResponse])? = nil,
        autoResumeClaim: AutoResumeClaim? = nil,
        relayServerURL: String = AppConfig.centralServerURL,
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.secureEnrolment = secureEnrolment
        self.secureChannelStatus = secureChannelStatus
        self.orderUninstall = orderUninstall
        self.makeDeviceApproval = makeDeviceApproval
        self.makeDeviceLink = makeDeviceLink
        self.listAccountDevices = listAccountDevices
        self.autoResumeClaim = autoResumeClaim
        self.relayServerURL = relayServerURL
        self.agentRepository = agentRepository
        self.authRepository = authRepository
        self.trustKeyPinning = trustKeyPinning
        self.deviceIdentityStore = deviceIdentityStore
        self.tokenStore = tokenStore
        self.router = router
        self.sleeper = sleeper
        self.now = now
        self.connectedAgentId = tokenStore.getAgentId()
        self.agents = agentRepository.currentAgents
    }

    convenience init(container: AppContainer) {
        self.init(
            agentRepository: container.agentRepository,
            authRepository: container.authRepository,
            trustKeyPinning: container.trustKeyPinning,
            deviceIdentityStore: container.deviceIdentityStore,
            tokenStore: container.tokenStore,
            router: container.router,
            secureEnrolment: container.secureEnrolment,
            secureChannelStatus: container.secureChannelStatus,
            orderUninstall: { [orders = container.secureDeviceOrders] agentId in
                try await orders.uninstall(agentId: agentId)
            },
            makeDeviceApproval: { [container] in container.makeDeviceApprovalModel() },
            makeDeviceLink: { [container] in container.makeDeviceLinkModel() },
            listAccountDevices: { [deviceRepository = container.deviceRepository] in
                try await deviceRepository.listDevices()
            },
            autoResumeClaim: container.autoResumeClaim
        )
    }

    isolated deinit {
        watcherTask?.cancel()
        otherDevicesTask?.cancel()
    }

    var isEmpty: Bool { agents.isEmpty }

    func observeAgents() async {
        for await list in agentRepository.agents() {
            agents = list
        }
    }

    func refresh() async {
        do {
            try await agentRepository.refreshAgents()
        } catch {
            message = "Failed to load agents: \(ErrorText.message(for: error))"
        }
    }

    func clearMessage() { message = nil }

    // MARK: - Connect (tap an agent card)

    /// Re-read the connected agent from its source of truth. This model is
    /// `@State`-held on the stack root and outlives every screen, while a
    /// notification deep link can switch agents behind it with no user action —
    /// so every reader of `connectedAgentId` (the connect short circuit, the
    /// delete teardown, the row badge) must re-sync before acting on it.
    func syncConnectedAgent() {
        connectedAgentId = tokenStore.getAgentId()
    }

    func connect(_ agent: AgentSummaryResponse) {
        connect(agent, then: .sessionList)
    }

    /// The agent's own settings. The app holds credentials for one agent at a
    /// time, so another agent is connected first, as a tap on its card does.
    func openSettings(_ agent: AgentSummaryResponse) {
        connect(agent, then: .agentSettings)
    }

    private func connect(_ agent: AgentSummaryResponse, then destination: Route) {
        guard !isConnecting else { return }
        syncConnectedAgent()
        if agent.agent_id == connectedAgentId {
            router.navigate(to: destination)
            return
        }
        isConnecting = true
        // This switch opens nothing over the new agent's sessions list, so a
        // drawer's earlier claim must not stop that list from resuming.
        autoResumeClaim?.clear()
        Task { [weak self] in
            guard let self else { return }
            defer { self.isConnecting = false }
            do {
                try await self.authRepository.connectAgentViaRelay(
                    agentId: agent.agent_id,
                    friendlyName: agent.name,
                    deviceId: self.deviceIdentityStore.getOrCreateDeviceId(),
                    deviceName: self.deviceIdentityStore.getDeviceName()
                )
                self.connectedAgentId = agent.agent_id
                self.router.navigate(to: destination)
            } catch {
                self.message = "Failed to connect: \(ErrorText.message(for: error))"
            }
        }
    }

    // MARK: - Remove

    func startRemove(_ agent: AgentSummaryResponse) {
        var enrolled = false
        if case .encrypted = secureChannelStatus?.state(of: agent) { enrolled = true }
        removal = AgentRemoval(
            agentId: agent.agent_id,
            agentName: agent.name,
            canUninstall: orderUninstall != nil && agent.online && agent.supports_uninstall_order && enrolled
        )
    }

    func dismissRemove() {
        guard removal?.working != true else { return }
        removal = nil
    }

    /// Removes the agent from the account. With `uninstall` the computer gets
    /// the order to uninstall Mobaide first, on its secure channel: when it
    /// does not take the order, nothing is removed.
    func confirmRemove(uninstall: Bool) {
        guard let asked = removal, !asked.working else { return }
        let ordersUninstall = uninstall && asked.canUninstall
        removal?.canUninstall = ordersUninstall
        removal?.working = true
        removal?.error = nil
        // Holds the model: a computer that took the order must leave the account too.
        Task {
            if ordersUninstall {
                do {
                    try await orderUninstall?(asked.agentId)
                } catch {
                    removal?.working = false
                    removal?.error = AgentRemovalCopy.uninstallFailed(asked.agentName, error: error)
                    return
                }
            }
            await removeFromAccount(asked, uninstalling: ordersUninstall)
        }
    }

    private func removeFromAccount(_ asked: AgentRemoval, uninstalling: Bool) async {
        defer { removal = nil }
        do {
            syncConnectedAgent()
            if asked.agentId == connectedAgentId {
                await authRepository.disconnectAgent()
                connectedAgentId = nil
            }
            try await agentRepository.deleteAgent(agentId: asked.agentId)
            // Drop any saved relay profile for the now-deleted agent.
            authRepository.removeRelayProfile(agentId: asked.agentId)
            if uninstalling {
                message = AgentRemovalCopy.uninstalling(asked.agentName)
            }
        } catch {
            message = uninstalling
                ? AgentRemovalCopy.stillInAccount(asked.agentName)
                : "Failed to remove agent: \(ErrorText.message(for: error))"
        }
    }

    // MARK: - QR pairing state machine

    func startScan() {
        resetPairing()
        pairingSheetPresented = true
    }

    /// The scanner sheet with the focus in its paste box.
    func startPaste() {
        startScan()
        pasteFirst = true
    }

    /// "Secure this computer": the steps first, then the same scanner. nil:
    /// the steps name no computer.
    func startSecure(_ agent: AgentSummaryResponse?) {
        startIntro(.secure(agent))
    }

    /// "Pair again": the command of the computer first, then the same scanner.
    func startPairAgain(_ agent: AgentSummaryResponse) {
        startIntro(.pairAgain(agent))
    }

    private func startIntro(_ intro: PairingIntro) {
        resetPairing()
        self.intro = intro
        pairingSheetPresented = true
    }

    func continueToScanner() {
        intro = nil
    }

    var canApproveFromDevice: Bool { makeDeviceLink != nil }

    /// "Approve from another device" of the enrolment prompt: this device's
    /// approval code in the pairing sheet.
    func startApprovalFromPhone() {
        guard makeDeviceLink != nil else { return }
        resetPairing()
        pairingSheetPresented = true
        startDeviceLink()
    }

    /// "Approve from another device": this device's approval code in the
    /// same sheet, in place of the steps.
    func startDeviceLink() {
        guard let makeDeviceLink else { return }
        intro = nil
        qrPairing = .idle
        let link = makeDeviceLink()
        deviceLink = link
        link.start()
    }

    /// The flows that must not close by a swipe.
    var isPairingBusy: Bool {
        qrPairing.isClaiming || deviceApproval?.isBusy == true || deviceLink?.isBusy == true
    }

    /// Scanner or paste box delivered a raw string: a version 1 or version 2
    /// code, a pairing link, or an approval code of another device. Parse →
    /// expiry → TOFU → confirm. The pairing sheet stays open; only its
    /// content swaps.
    func onScanResult(_ raw: String) {
        if DeviceLink.hasCodeTag(raw) {
            guard let makeDeviceApproval else {
                qrPairing = .error("This code needs a newer Mobaide app.")
                return
            }
            let approval = makeDeviceApproval()
            approval.onCode(raw)
            deviceApproval = approval
            return
        }
        switch PairingPayload.parse(raw) {
        case nil:
            qrPairing = .error("Scanned QR is not a Mobaide pairing code.")
        case .version1(let payload):
            _ = confirmPairing(payload)
        case .version2(let code):
            onVersion2Code(code)
        }
    }

    /// Expiry and relay trust pin, then the confirm step. False when refused.
    private func confirmPairing(_ payload: ParsedQrPairingPayload) -> Bool {
        if payload.expUnix <= Int64(now().timeIntervalSince1970) {
            qrPairing = .error("QR expired. Render a fresh one on the agent.")
            return false
        }
        switch trustKeyPinning.verifyOrPin(relayUrl: payload.relayUrl, fingerprint: payload.trustKeyFp) {
        case .mismatch:
            qrPairing = .error(
                "Trust key changed for \(payload.relayUrl) — possible MITM. Refusing to claim. "
                    + "If you intentionally rotated the relay key, clear app data to re-pin."
            )
            return false
        case .match, .pinned:
            qrPairing = .confirming(payload)
            return true
        }
    }

    /// A pairing code is claimed at the relay as a version 1 code, and the
    /// device enrols when the computer is online. An enrolment code makes no
    /// relay claim: it must not be expired, and the computer must be in this
    /// account's list already.
    private func onVersion2Code(_ code: ParsedPairingCodeV2) {
        guard secureEnrolment != nil else {
            qrPairing = .error("This code needs a newer Mobaide app.")
            return
        }
        guard code.isEnrolmentCode else {
            let payload = ParsedQrPairingPayload(
                version: "MOBA2",
                relayUrl: code.relayUrl,
                nonce: code.nonce,
                trustKeyFp: code.trustKeyFp,
                expUnix: code.expUnix
            )
            if confirmPairing(payload) {
                pendingSecret = PendingSecret(
                    agentKey: code.agentKeyBytes, pairingSecret: code.pairingSecret, afterPairing: true
                )
            }
            return
        }
        if code.expUnix <= Int64(now().timeIntervalSince1970) {
            qrPairing = .error(SecureEnrolment.codeExpired)
            return
        }
        guard WireID.isValidAgentId(code.agentId) else {
            qrPairing = .error(SecureEnrolment.invalidComputer)
            return
        }
        pendingSecret = PendingSecret(
            agentKey: code.agentKeyBytes, pairingSecret: code.pairingSecret, afterPairing: false
        )
        qrPairing = .securing(friendlyName: nil)
        let agentId = code.agentId
        // The relay URL of an enrolment code refuses nothing: the agent often
        // knows the relay under another URL than this app. The check is that
        // the computer is in this account's list; the URL only selects the
        // text when it is not.
        let notInListMessage = SecureEnrolment.notInListMessage(
            codeRelayURL: code.relayUrl, serverURL: relayServerURL
        )
        enrolTask = Task { [weak self] in
            guard let self else { return }
            let agent: AgentSummaryResponse?
            do {
                agent = try await self.agentRepository.resolveAgent(id: agentId)
            } catch {
                guard case .securing = self.qrPairing else { return }
                self.pendingSecret = nil
                self.qrPairing = .error("Could not load your computers: \(ErrorText.message(for: error))")
                return
            }
            guard case .securing = self.qrPairing else { return }
            guard let agent else {
                self.pendingSecret = nil
                self.qrPairing = .error(notInListMessage)
                return
            }
            self.enrol(agentId: agent.agent_id, friendlyName: agent.name, replacingPin: false)
        }
    }

    /// Opens the one connection that enrols this device, with the key and the
    /// secret of the scanned code. The pin is written only after the computer
    /// accepted that connection.
    private func enrol(agentId: String, friendlyName: String, replacingPin: Bool) {
        guard let pending = pendingSecret, let secureEnrolment else { return }
        qrPairing = .securing(friendlyName: friendlyName)
        enrolTask = Task { [weak self, secureChannelStatus] in
            let outcome = await secureEnrolment.enrol(
                agentId: agentId,
                agentKey: pending.agentKey,
                pairingSecret: pending.pairingSecret,
                replacingPin: replacingPin
            )
            if outcome == .enrolled {
                secureChannelStatus?.pinChanged(agentId: agentId)
            }
            guard let self, case .securing = self.qrPairing else { return }
            switch outcome {
            case .enrolled:
                self.pendingSecret = nil
                self.qrPairing = pending.afterPairing
                    ? .success(agentId: agentId, friendlyName: friendlyName)
                    : .secured(friendlyName: friendlyName)
                if pending.afterPairing {
                    self.checkOtherDevices(agentId: agentId)
                }
            case .confirmReplacement(let savedFingerprint, let newFingerprint):
                self.qrPairing = .confirmingKeyReplacement(
                    agentId: agentId,
                    friendlyName: friendlyName,
                    savedFingerprint: savedFingerprint,
                    newFingerprint: newFingerprint
                )
            case .failed(let failure):
                self.pendingSecret = nil
                self.qrPairing = pending.afterPairing
                    ? .notSecured(
                        friendlyName: friendlyName,
                        message: SecureChannelCopy.pairedNotEnrolled(failure.message),
                        waysIn: true
                    )
                    : .error(failure.message)
            }
        }
    }

    /// Reads the devices of the account after a pairing code pinned a new
    /// computer. The result shows at once; a failed or slow read adds no line.
    private func checkOtherDevices(agentId: String) {
        guard let listAccountDevices else { return }
        let ownDeviceId = deviceIdentityStore.getOrCreateDeviceId()
        otherDevicesTask?.cancel()
        otherDevicesTask = Task { [weak self] in
            guard let devices = try? await listAccountDevices(), !Task.isCancelled,
                  let self, case .success(let shownId, _) = self.qrPairing, shownId == agentId
            else { return }
            self.otherDevicesNeedApproval = devices.contains { $0.device_id != ownDeviceId }
        }
    }

    /// The user confirmed that the new key is the key of their own computer.
    func confirmKeyReplacement() {
        guard case .confirmingKeyReplacement(let agentId, let friendlyName, _, _) = qrPairing else { return }
        enrol(agentId: agentId, friendlyName: friendlyName, replacingPin: true)
    }

    /// The computer is paired and online. With a version 2 code the device
    /// enrols now. A version 1 code enrols nothing: the computer is in the
    /// account, and this device still needs one of the two ways in.
    private func pairedAndOnline(agentId: String, friendlyName: String) {
        guard pendingSecret == nil else {
            enrol(agentId: agentId, friendlyName: friendlyName, replacingPin: false)
            return
        }
        let state = secureChannelStatus?.state(
            agentId: agentId, protocolVersion: agentRepository.agent(id: agentId)?.agent_protocol_version
        )
        guard let state, state.isBlocking else {
            qrPairing = .success(agentId: agentId, friendlyName: friendlyName)
            return
        }
        qrPairing = .notSecured(
            friendlyName: friendlyName,
            message: SecureChannelCopy.pairedNotEnrolled(
                state == .updateComputer ? SecureChannelCopy.updateComputer : SecureChannelCopy.pairedSecureNext
            ),
            waysIn: state != .updateComputer
        )
    }

    func onScanCancelled() {
        dismissPairing()
    }

    func confirmClaim() {
        guard case .confirming(let payload) = qrPairing else { return }
        qrPairing = .claiming(payload)
        Task { [weak self] in
            guard let self else { return }
            let request = PairingClaimRequest(
                nonce: payload.nonce,
                trust_key_fp: payload.trustKeyFp,
                mobile_device_id: self.deviceIdentityStore.getOrCreateDeviceId(),
                mobile_device_name: self.deviceIdentityStore.getDeviceName(),
                platform: "ios"
            )
            do {
                let response = try await self.agentRepository.claimAgentByPairing(request: request)
                self.startWaitingForOnlineWatcher(
                    agentId: response.agent_id,
                    friendlyName: response.agent_friendly_name,
                    wsDeliveredAtClaim: response.ws_delivered
                )
            } catch let error as APIError where error.code == 410 {
                self.qrPairing = .error("Pairing code consumed or expired. Render a fresh QR on the agent.")
            } catch {
                self.qrPairing = .error("Pairing failed: \(ErrorText.message(for: error))")
            }
        }
    }

    /// Abandon the pairing UI (Confirming cancel / Waiting "Stop waiting" /
    /// WaitTimedOut close / Success OK / Error close). Does not undo an
    /// already-succeeded claim.
    func dismissPairing() {
        resetPairing()
        pairingSheetPresented = false
    }

    /// Give the agent another `waitForOnlineTimeoutSeconds` after a `.waitTimedOut`.
    func keepWaiting() {
        guard case .waitTimedOut(let agentId, let friendlyName, let ws) = qrPairing else { return }
        startWaitingForOnlineWatcher(agentId: agentId, friendlyName: friendlyName, wsDeliveredAtClaim: ws)
    }

    /// Cancel the watcher and reset to idle without touching sheet presentation
    /// — the pairing sheet's `onDismiss` calls this so a swipe-to-close still
    /// tears the watcher down cleanly.
    func resetPairing() {
        watcherTask?.cancel()
        watcherTask = nil
        otherDevicesTask?.cancel()
        otherDevicesTask = nil
        otherDevicesNeedApproval = false
        intro = nil
        pasteFirst = false
        pendingSecret = nil
        qrPairing = .idle
        deviceApproval = nil
        deviceLink?.cancel()
        deviceLink = nil
    }

    // MARK: - 60 s waiting-for-online watcher

    private func startWaitingForOnlineWatcher(agentId: String, friendlyName: String, wsDeliveredAtClaim: Bool?) {
        watcherTask?.cancel()
        watcherTask = nil
        qrPairing = .waitingForOnline(
            agentId: agentId,
            friendlyName: friendlyName,
            elapsedSeconds: 0,
            wsDeliveredAtClaim: wsDeliveredAtClaim
        )

        // The status_changed event can race ahead of the claim's own REST
        // refresh; if the agent already reads online, succeed immediately.
        if isAgentOnline(agentId) {
            pairedAndOnline(agentId: agentId, friendlyName: friendlyName)
            return
        }

        watcherTask = Task { [weak self] in
            guard let self else { return }
            // Defensive resync in case status_changed landed between the claim
            // refresh and the watcher starting; the poll below still catches
            // WS pushes regardless.
            try? await self.agentRepository.refreshAgents()
            do {
                for elapsed in 1...Self.waitForOnlineTimeoutSeconds {
                    try Task.checkCancellation()
                    try await self.sleeper.sleep(for: .seconds(1))
                    // The deadline tick always resyncs, so the verdict below is
                    // read fresh from the relay rather than from a stale cache.
                    if elapsed % Self.defensiveRefetchSeconds == 0
                        || elapsed == Self.waitForOnlineTimeoutSeconds {
                        try? await self.agentRepository.refreshAgents()
                        // `try?` also swallows the CancellationError a dismiss or
                        // re-scan raises mid-request; without this a cancelled
                        // watcher would write `.success` over `.idle` or a newer wait.
                        try Task.checkCancellation()
                    }
                    if self.isAgentOnline(agentId) {
                        self.pairedAndOnline(agentId: agentId, friendlyName: friendlyName)
                        return
                    }
                    guard case .waitingForOnline(let waitingId, _, _, let ws) = self.qrPairing,
                          waitingId == agentId
                    else { return }
                    self.qrPairing = .waitingForOnline(
                        agentId: agentId,
                        friendlyName: friendlyName,
                        elapsedSeconds: elapsed,
                        wsDeliveredAtClaim: ws
                    )
                }
                // Not a failure: the claim landed and the agent stays paired; it
                // just has not connected back inside the budget.
                self.qrPairing = .waitTimedOut(
                    agentId: agentId,
                    friendlyName: friendlyName,
                    wsDeliveredAtClaim: wsDeliveredAtClaim
                )
            } catch {
                // Cancellation (dismiss / re-scan / deinit) unwinds here.
                self.watcherCancellationObserved = true
            }
        }
    }

    private func isAgentOnline(_ agentId: String) -> Bool {
        agentRepository.currentAgents.first { $0.agent_id == agentId }?.online == true
    }

    /// Body of the "Agent not online yet" sheet. Same wording as Android
    /// (`buildWaitTimeoutMessage`) and web (`waitTimeoutMessage`), and neutral
    /// about the agent host's service manager.
    static func waitTimeoutMessage(friendlyName: String, wsDeliveredAtClaim: Bool?) -> String {
        var parts = [
            "‘\(friendlyName)’ was paired to your account but hasn't connected within "
                + "\(waitForOnlineTimeoutSeconds) s. It will show as Online in your agents list "
                + "as soon as its relay client connects."
        ]
        switch wsDeliveredAtClaim {
        case .some(true):
            parts.append("The relay delivered credentials to the agent, but its tunnel hasn't connected yet.")
        case .some(false):
            parts.append("Credentials were staged for the agent's next reconnect.")
        case .none:
            break
        }
        parts.append(
            "Check that the agent service is running on that host, or run `mobaide-agent show-qr` "
                + "there to restart pairing."
        )
        return parts.joined(separator: " ")
    }
}

#if DEBUG
extension AgentListModel {
    static let devPairingCodeKey = "MobaideDevPairingCode"
    /// Once per process, as the dev sign-in: a relaunch with the same code
    /// is a new process.
    static var devPairingCodeTaken = false

    /// Debug builds only: the simulator has no camera, so a launch argument
    /// `-MobaideDevPairingCode <code>` takes the same path as a scan. Not after
    /// a failed list: a session that the server refuses must not use the code up.
    func scanDevPairingCodeIfRequested(defaults: UserDefaults = .standard) {
        guard !Self.devPairingCodeTaken, message == nil,
              let code = defaults.string(forKey: Self.devPairingCodeKey), !code.isEmpty
        else { return }
        Self.devPairingCodeTaken = true
        startScan()
        onScanResult(code)
    }
}
#endif
