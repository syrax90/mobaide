import Foundation
import Security

/// The new device's side of a device approval (PROTOCOL.md, "Secure channel
/// device approval", "New device"): a link at the relay, an approval code
/// with a link secret that stays in memory, and the agent keys from the
/// sealed value, pinned under the signed-in account, each with its approval
/// ticket when the approving device made one.
///
/// A key is pinned only from a value that opened with the link secret and
/// passed every rule; the relay cannot make or change one.
struct SecureDeviceLinking: Sendable {
    static let pollInterval: Duration = .seconds(2)

    enum StartFailure: Error, Equatable, Sendable {
        case signedOut
        case keysUnreadable
        case noDeviceKey
        case tooManyLinks
        case failed(String)
    }

    /// One link and its code. The secret lives only in this value.
    struct Link: Sendable, CustomStringConvertible {
        let userId: String
        let code: ApprovalCode
        let text: String
        let expiresAt: Date

        var description: String { "DeviceLink" }
    }

    enum Poll: Equatable, Sendable {
        case waiting
        case ready(sealed: String)
        /// `404`: the code expired, or the relay no longer knows the link.
        case expired
        /// No answer this time: ask again.
        case unanswered
    }

    enum PinOutcome: Equatable, Sendable {
        case pinned
        /// The same key was pinned for this account already.
        case unchanged
        /// A different key is pinned for this agent under some account here.
        case confirmReplacement(savedFingerprint: String, newFingerprint: String)
        case failed
    }

    let keyring: SecureChannelKeyring
    let centralAPI: CentralAPI
    let userIdentityStore: UserIdentityStore
    let sessionManager: SessionManager
    let orderQueue: SecureOrderQueue
    let transports: SecureTransportFactory
    let requests: SecureRequestRouter
    let orders: SecureDeviceOrders
    let deviceId: @Sendable () -> String
    let deviceName: @Sendable () -> String
    var randomBytes: @Sendable (Int) -> Data? = SecureDeviceLinking.secureRandomBytes

    /// The platform CSPRNG. nil when it fails: then no code is made.
    static func secureRandomBytes(_ count: Int) -> Data? {
        var bytes = [UInt8](repeating: 0, count: count)
        guard SecRandomCopyBytes(kSecRandomDefault, count, &bytes) == errSecSuccess else { return nil }
        return Data(bytes)
    }

    /// Steps 1 and 2: the device key, a link, a secret, the code.
    func start() async -> Result<Link, StartFailure> {
        guard let userId = keyring.userId, let userToken = userIdentityStore.getUserAccessToken() else {
            return .failure(.signedOut)
        }
        let deviceKey: X25519KeyPair
        do {
            guard let existing = try keyring.existingDeviceKey(userId: userId) else { return .failure(.noDeviceKey) }
            deviceKey = existing
        } catch {
            return .failure(.keysUnreadable)
        }
        let created: DeviceLinkCreateResponse
        do {
            created = try await centralAPI.createDeviceLink(userToken: userToken)
        } catch let error as APIError where error.code == 429 {
            return .failure(.tooManyLinks)
        } catch {
            return .failure(.failed(ErrorText.message(for: error)))
        }
        guard let secret = randomBytes(DeviceLink.secretLength), secret.count == DeviceLink.secretLength else {
            await delete(linkId: created.link_id)
            return .failure(.failed(DeviceLinkCopy.noRandom))
        }
        let code = ApprovalCode(
            linkId: created.link_id,
            expUnix: created.expires_at,
            deviceKey: DeviceLink.hex(deviceKey.publicKey),
            linkSecret: DeviceLink.hex(secret),
            deviceId: deviceId(),
            platform: DeviceHello.platformIOS,
            name: DeviceHello.cleanName(deviceName()),
            caps: [DeviceLink.ticketCap]
        )
        guard let text = try? code.encoded() else {
            await delete(linkId: created.link_id)
            return .failure(.failed(DeviceLinkCopy.relayAnswerInvalid))
        }
        return .success(Link(
            userId: userId,
            code: code,
            text: text,
            expiresAt: Date(timeIntervalSince1970: TimeInterval(created.expires_at))
        ))
    }

    func poll(_ link: Link) async -> Poll {
        guard let userToken = userIdentityStore.getUserAccessToken() else { return .unanswered }
        do {
            let state = try await centralAPI.getDeviceLink(userToken: userToken, linkId: link.code.linkId)
            if state.status == DeviceLinkStatusResponse.ready, let sealed = state.sealed {
                return .ready(sealed: sealed)
            }
            return .waiting
        } catch let error as APIError where error.code == 404 {
            return .expired
        } catch {
            return .unanswered
        }
    }

    /// Step 3. nil when the value does not open or breaks a rule.
    func open(_ sealed: String, link: Link) -> LinkedAgents? {
        guard let secret = link.code.linkSecretBytes, let deviceKey = link.code.deviceKeyBytes else { return nil }
        return try? DeviceLink.open(sealed, secret: secret, linkId: link.code.linkId, deviceKey: deviceKey)
    }

    /// Pins one agent. Only the pin of the signed-in account counts. No pin: the key is pinned at
    /// once. A different key needs the user's yes first, and without it no ticket is stored.
    /// `failed` also when the ticket was not saved: without it this device cannot enrol.
    func pin(_ agent: LinkedAgents.Agent, approvedBy: String, link: Link, replacing: Bool) async -> PinOutcome {
        guard let key = DeviceLink.bytes(hex: agent.agentKey), key.count == Noise.dhLength else { return .failed }
        let userId = link.userId
        let current: Data?
        do {
            current = try keyring.pinnedAgentKey(userId: userId, agentId: agent.agentId)
        } catch {
            return .failed
        }
        if current == key {
            guard await rememberOrder(agent, approvedBy: approvedBy, link: link) else { return .failed }
            if agent.order == .ticket {
                // The next `requests` connection carries the ticket: an open
                // one goes, and a hold after `device_not_enrolled` ends.
                await requests.close(agentId: agent.agentId)
            }
            return .unchanged
        }
        if let current, !replacing {
            return .confirmReplacement(
                savedFingerprint: SecureChannelKeyring.fingerprint(of: current),
                newFingerprint: SecureChannelKeyring.fingerprint(of: key)
            )
        }
        let replacesPin = current != nil
        let saved = await sessionManager.persistForAccount(expectedUserId: userId) { [keyring] in
            (try? keyring.pinAgentKey(key, userId: userId, agentId: agent.agentId, replacing: replacesPin)) != nil
        }
        guard saved == true else { return .failed }
        // The ticket is stored before a connection opens with the new pin, so
        // the first open request to the agent carries it.
        let remembered = await rememberOrder(agent, approvedBy: approvedBy, link: link)
        transports.rerouteConnections(agentId: agent.agentId)
        await requests.close(agentId: agent.agentId)
        return remembered ? .pinned : .failed
    }

    /// For an agent whose key is pinned now. The ticket of the agent is stored
    /// next to its pin. An agent whose add order waits in the approving
    /// device's queue shows "Waiting for the approval" instead of "removed"
    /// until it opens. False when the ticket was not saved.
    private func rememberOrder(_ agent: LinkedAgents.Agent, approvedBy: String, link: Link) async -> Bool {
        let userId = link.userId
        let saved = await sessionManager.persistForAccount(expectedUserId: userId) { [orderQueue, keyring] in
            switch agent.order {
            case .ticket:
                try? orderQueue.clearApprovalMark(agentId: agent.agentId, userId: userId)
                guard let ticket = agent.ticket,
                      (try? keyring.storeApprovalTicket(
                          ticket, approvedBy: approvedBy, userId: userId, agentId: agent.agentId
                      )) != nil
                else { return false }
            case .queued:
                try? orderQueue.setApprovalMark(agentId: agent.agentId, approvedBy: approvedBy, userId: userId)
            case .sent:
                try? orderQueue.clearApprovalMark(agentId: agent.agentId, userId: userId)
            }
            // The new approval takes the place of one that the computer refused.
            try? orderQueue.clearApprovalRefusal(agentId: agent.agentId, userId: userId)
            return true
        }
        return saved == true || agent.order != .ticket
    }

    /// After the tickets of an approval were stored: the computers that are
    /// online get theirs at once.
    func presentTickets() async {
        await orders.presentTickets()
    }

    /// Step 5, and the cancel action. `204` also for a link that is gone.
    func delete(linkId: String) async {
        guard let userToken = userIdentityStore.getUserAccessToken() else { return }
        try? await centralAPI.deleteDeviceLink(userToken: userToken, linkId: linkId)
    }
}
