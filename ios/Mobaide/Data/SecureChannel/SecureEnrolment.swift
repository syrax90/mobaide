import Foundation

/// Enrols this device with one agent (PROTOCOL.md, "Secure channel pairing
/// code version 2"): one `requests` connection with the agent key and the
/// pairing secret of a code, and a pin only after the open result `ok`.
///
/// The agent key comes from the code that the user read at the computer,
/// never from the relay. While the enrolment runs, the key ring blocks every
/// other connection to the agent; after the pin, each open connection to the
/// agent is ended so that it opens again as a secure one.
struct SecureEnrolment: Sendable {
    enum Outcome: Equatable, Sendable {
        case enrolled
        /// A different key is pinned for this agent: show both fingerprints,
        /// ask the user, then call again with `replacingPin: true`. Nothing
        /// was sent.
        case confirmReplacement(savedFingerprint: String, newFingerprint: String)
        case failed(Failure)
    }

    enum Failure: Equatable, Sendable {
        case signedOut
        case keysUnreadable
        /// The account has no device key. An enrolment never makes one.
        case noDeviceKey
        case invalidCode
        /// The open result: the secret is wrong, used or expired.
        case pairingRefused
        /// The open result: the computer refuses browsers.
        case browsersRefused
        case refused
        /// The handshake failed: the key of the code is not the key of this agent.
        case keyMismatch
        case computerOffline
        case computerOutdated
        case noConnection
        /// The relay did not give a token for the connection.
        case serverUnreachable
        case timedOut
        /// The agent enrolled the device, but the pin was not saved.
        case pinNotSaved

        /// The same texts as on Android and web for the same cases.
        var message: String {
            switch self {
            case .signedOut:
                "Sign in to Mobaide again."
            case .keysUnreadable:
                SecureChannelCopy.keysUnreadable
            case .noDeviceKey:
                "This device has no key for your account. Sign in again, then scan a new code."
            case .invalidCode:
                SecureEnrolment.invalidComputer
            case .pairingRefused:
                "The computer refused the code. On the computer, run mobaide-agent devices add again "
                    + "(on Windows, as administrator) and scan the new code."
            case .browsersRefused:
                SecureChannelCopy.browsersRefused + " " + SecureChannelCopy.browsersRefusedDetail
            case .refused:
                "The computer refused the connection. Try again."
            case .keyMismatch:
                "The computer did not prove the key of this code. On the computer, run "
                    + "mobaide-agent devices add again (on Windows, as administrator) and scan the new code."
            case .computerOffline:
                "The computer is offline. Start Mobaide on the computer and scan a new code."
            case .computerOutdated:
                "Update Mobaide on your computer. Then scan a new code."
            case .noConnection:
                "Could not connect to the computer. Scan a new code and try again."
            case .serverUnreachable:
                "Could not reach the server. Check your connection and try again."
            case .timedOut:
                "The computer did not answer in time. Scan a new code."
            case .pinNotSaved:
                "The key of this computer could not be saved on this device."
            }
        }
    }

    static let codeExpired =
        "This code expired. On the computer, run mobaide-agent devices add again "
        + "(on Windows, as administrator) and scan the new code."
    static let otherServer = "This code is for a different server."

    /// The text for an enrolment code whose computer is not in the account's
    /// list. "A different server" only when both URLs can be read and differ;
    /// a URL that is missing or cannot be read never gives that text.
    static func notInListMessage(codeRelayURL: String, serverURL: String?) -> String {
        func comparable(_ url: String?) -> String? {
            guard let url else { return nil }
            let normalized = TrustKeyPinning.normalize(url)
            guard let host = URL(string: normalized)?.host, !host.isEmpty else { return nil }
            return normalized
        }
        guard let code = comparable(codeRelayURL), let server = comparable(serverURL), code != server else {
            return notInAccount
        }
        return otherServer
    }
    static let notInAccount =
        "This computer is not in your account. Sign in with the account that paired this computer."
    static let invalidComputer = "This code names a computer with an ID that is not valid."

    let keyring: SecureChannelKeyring
    let transports: SecureTransportFactory
    let requests: SecureRequestRouter
    let sessionManager: SessionManager
    let userIdentityStore: UserIdentityStore
    let tokenStore: TokenStore
    let agentTokens: any AgentTokenProviding
    let mintToken: @Sendable (_ userToken: String, _ agentId: String) async throws -> String
    let relayServerURL: @Sendable () -> String
    var sleeper: any Sleeper = ContinuousSleeper()
    var limit: Duration = .seconds(30)

    func enrol(agentId: String, agentKey: Data, pairingSecret: String, replacingPin: Bool) async -> Outcome {
        guard WireID.isValidAgentId(agentId), agentKey.count == Noise.dhLength else {
            return .failed(.invalidCode)
        }
        guard let userId = keyring.userId,
              let userToken = userIdentityStore.getUserAccessToken()
        else { return .failed(.signedOut) }

        // The device key is only read here. Sign-in and app start make it; a
        // key made here could come back after an account deletion took it.
        let deviceKey: X25519KeyPair
        do {
            // The question is for the device: a different key that any
            // account here has pinned for this agent ID needs the user's
            // answer first. Nothing is sent before it.
            let pinnedKeys = try keyring.pinnedAgentKeysOfAllAccounts(agentId: agentId, first: userId)
            if !replacingPin, let pinned = pinnedKeys.first(where: { $0 != agentKey }) {
                return .confirmReplacement(
                    savedFingerprint: SecureChannelKeyring.fingerprint(of: pinned),
                    newFingerprint: SecureChannelKeyring.fingerprint(of: agentKey)
                )
            }
            guard let existing = try keyring.existingDeviceKey(userId: userId) else {
                return .failed(.noDeviceKey)
            }
            deviceKey = existing
        } catch {
            return .failed(.keysUnreadable)
        }

        // Pairing order: this connection completes before any other
        // connection to the agent opens.
        keyring.beginEnrolment(agentId: agentId)
        defer { keyring.endEnrolment(agentId: agentId) }

        let token: String
        do {
            token = try await accessToken(agentId: agentId, userToken: userToken)
        } catch {
            return .failed(.serverUnreachable)
        }
        guard let connection = transports.makeRequestsConnection(
            agentId: agentId,
            relayServerURL: relayServerURL(),
            token: token,
            enrolment: (agentKey: agentKey, deviceKey: deviceKey, pairingSecret: pairingSecret)
        ) else { return .failed(.noConnection) }

        let failure = await open(connection)
        connection.close(code: WebSocketCore.normalCloseCode, reason: "")
        if let failure {
            return .failed(failure)
        }

        let pinned = await sessionManager.persistForAccount(expectedUserId: userId) { [keyring] in
            (try? keyring.pinAgentKey(agentKey, userId: userId, agentId: agentId, replacing: replacingPin)) != nil
        }
        guard pinned == true else { return .failed(.pinNotSaved) }

        keyring.endEnrolment(agentId: agentId)
        transports.rerouteConnections(agentId: agentId)
        await requests.close(agentId: agentId)
        return .enrolled
    }

    /// The token of the agent connection in use, or one minted for this agent
    /// alone and not kept.
    private func accessToken(agentId: String, userToken: String) async throws -> String {
        if tokenStore.getAgentId() == agentId, let current = await agentTokens.validToken() {
            return current.value
        }
        return try await mintToken(userToken, agentId)
    }

    /// nil when the open result was `ok`.
    private func open(_ connection: SecureWebSocketConnection) async -> Failure? {
        let timeout = Task { [sleeper, limit] in
            guard (try? await sleeper.sleep(for: limit)) != nil else { return }
            connection.cancel()
        }
        defer { timeout.cancel() }
        let events = connection.events
        connection.start()
        for await event in events {
            switch event {
            case .opened:
                return nil
            case .closed(let code, _):
                return failure(closeCode: code, refusal: connection.refusal)
            case .failed:
                return .noConnection
            case .text, .binary:
                continue
            }
        }
        return .timedOut
    }

    /// The open result decides when there is one. Without it, the close code
    /// is a hint that only selects the text of the message.
    private func failure(closeCode: UInt16, refusal: SecureOpenRefusal?) -> Failure {
        switch refusal {
        case .pairingRefused: return .pairingRefused
        case .browsersRefused: return .browsersRefused
        case .deviceNotEnrolled, .openRefused, .approvalRefused: return .refused
        case nil: break
        }
        switch closeCode {
        case SecureChannelCloseCode.handshakeFailed: return .keyMismatch
        case SecureChannelCloseCode.agentOffline: return .computerOffline
        case SecureChannelCloseCode.unavailable: return .computerOutdated
        case SecureChannelCloseCode.timeout: return .timedOut
        case WebSocketCore.authFailedCloseCode, WebSocketCore.adminRevokedCloseCode: return .signedOut
        default: return .refused
        }
    }
}
