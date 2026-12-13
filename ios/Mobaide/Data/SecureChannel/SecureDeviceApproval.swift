import Foundation

/// The approving device's side of a device approval (PROTOCOL.md, "Secure
/// channel device approval", "Approving device"): for each agent of the
/// account that this account has pinned, an approval ticket for the new
/// device, or an add order to an agent that reads no tickets. Then the agent
/// keys and the tickets sealed with the link secret of the code, for the new
/// device.
struct SecureDeviceApproval: Sendable {
    enum CodeCheck: Equatable, Sendable {
        case valid(ApprovalCode)
        case invalid
        /// Its expiry passed more than 60 seconds ago.
        case expired
        /// The code carries this device's own key.
        case ownKey
        case keysUnreadable
        case signedOut
    }

    struct ComputerResult: Equatable, Sendable, Identifiable {
        enum Outcome: Equatable, Sendable {
            case approved
            /// The new device carries an approval ticket to the computer
            /// itself: no order went out, and none waits on this device.
            case carried
            /// The add order waits in the queue until the computer is online.
            case waiting
            case refused(Refusal)
            /// The computer can use the secure channel, and this device has
            /// no pinned key for it: no order went to it.
            case notIncluded
        }

        enum Refusal: Equatable, Sendable {
            case browsersRefused
            /// `404`: the computer runs a Mobaide from before device approval.
            case outdated
            /// The order queue is full: the order was not saved.
            case queueFull
            /// The computer's record of this device has the platform `web`.
            case browsersCannotApprove
            /// `ordered_at` is far from the computer's clock.
            case orderOutOfDate
            /// The device was removed from the computer at or after `ordered_at`.
            case removedLater
            /// The order waits, but this device was removed from the computer or
            /// its pin is out of date, so it cannot deliver the order.
            case notEnrolledHere
            /// This device could not make the approval ticket.
            case ticketNotMade
            /// The ticket was made, but it did not reach the new device.
            case ticketNotDelivered
            case other(String?)
        }

        let agentId: String
        let name: String
        let outcome: Outcome
        var id: String { agentId }
    }

    enum Outcome: Equatable, Sendable {
        case done([ComputerResult])
        /// The sealed keys and tickets did not reach the new device. An add
        /// order that went out stays. No row is `carried`.
        case notDelivered([ComputerResult], message: String)
        /// The signed-in account has no pinned computer: nothing was sent.
        case noEncryptedComputer
        case failed(String)
    }

    let keyring: SecureChannelKeyring
    let orders: SecureDeviceOrders
    let centralAPI: CentralAPI
    let userIdentityStore: UserIdentityStore
    let deviceName: @Sendable () -> String
    /// The account's agent list, read again from `GET /api/agents`.
    let loadAgents: @Sendable () async throws -> [AgentSummaryResponse]
    /// The secure channel state of a computer on this device, read on the main actor.
    let secureState: @MainActor @Sendable (AgentSummaryResponse) -> SecureChannelState
    var now: @Sendable () -> Date = { Date() }

    /// Step 1: a code that breaks a rule, that expired, or that carries this
    /// device's own key is refused.
    func check(_ text: String) -> CodeCheck {
        guard let code = ApprovalCode.parse(text.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            return .invalid
        }
        guard !code.isExpired(now: now()) else { return .expired }
        guard let userId = keyring.userId else { return .signedOut }
        do {
            if let own = try keyring.existingDeviceKey(userId: userId), DeviceLink.hex(own.publicKey) == code.deviceKey {
                return .ownKey
            }
        } catch {
            return .keysUnreadable
        }
        return .valid(code)
    }

    /// Steps 3 to 5, after the user approved.
    func approve(_ code: ApprovalCode) async -> Outcome {
        // The moment the user approved: `ordered_at` of every ticket and add order.
        let orderedAt = now()
        guard let userId = keyring.userId else { return .failed(SecureEnrolment.Failure.signedOut.message) }
        guard let secret = code.linkSecretBytes, let newDeviceKey = code.deviceKeyBytes,
              let addOrder = try? SecureDeviceOrders.addOrderBody(for: code, orderedAt: orderedAt)
        else { return .failed(DeviceApprovalCopy.invalidCode) }
        let pins: [String: Data]
        let ownKey: X25519KeyPair
        do {
            guard let existing = try keyring.existingDeviceKey(userId: userId) else { return .noEncryptedComputer }
            ownKey = existing
            pins = try keyring.pinnedAgentKeys()
        } catch {
            return .failed(SecureChannelCopy.keysUnreadable)
        }
        let agents: [AgentSummaryResponse]
        do {
            agents = try await loadAgents()
        } catch {
            return .failed(DeviceApprovalCopy.couldNotLoadComputers(ErrorText.message(for: error)))
        }
        // One order for each agent ID, also when the relay's list names an agent twice.
        var seen: Set<String> = []
        let targets = agents.filter { pins[$0.agent_id] != nil && seen.insert($0.agent_id).inserted }
        guard !targets.isEmpty else { return .noEncryptedComputer }

        // The first rule that fits decides. A computer this device cannot use (removed, pin out of
        // date, or its own approval on the way) would refuse the ticket and never get an order: it
        // stays out of the sealed value. A new device and a computer that both read tickets get a
        // ticket (no order, no queue entry, the computer can be offline); every other computer, an add order.
        var decided: [ComputerResult] = []
        var tickets: [String: String] = [:]
        var reachable: [AgentSummaryResponse] = []
        for agent in targets {
            let agentId = agent.agent_id
            if Self.blocksDelivery(await secureState(agent)) || keyring.heldApprovalTicket(agentId: agentId) != nil {
                decided.append(ComputerResult(agentId: agentId, name: agent.name, outcome: .refused(.notEnrolledHere)))
            } else if code.readsTickets, agent.supports_approval_tickets, let agentKey = pins[agentId] {
                let ticket = try? ApprovalTicket.make(
                    approverKey: ownKey,
                    agentKey: agentKey,
                    agentId: agentId,
                    deviceKey: newDeviceKey,
                    platform: code.platform,
                    deviceId: code.deviceId,
                    orderedAt: SecureDeviceOrders.unixSeconds(orderedAt)
                )
                tickets[agentId] = ticket
                decided.append(ComputerResult(
                    agentId: agentId, name: agent.name, outcome: ticket == nil ? .refused(.ticketNotMade) : .carried
                ))
            } else {
                reachable.append(agent)
            }
        }

        let attempted = await withTaskGroup(of: (agent: AgentSummaryResponse, requestId: String?, result: ComputerResult).self) {
            group in
            for agent in reachable {
                group.addTask {
                    let (requestId, outcome) = await orders.placeOrder(
                        agentId: agent.agent_id,
                        path: SecureDeviceOrders.devicesPath,
                        body: addOrder,
                        online: agent.online,
                        supportsDeviceOrders: agent.supports_device_orders,
                        deviceName: code.name
                    )
                    let result = ComputerResult(agentId: agent.agent_id, name: agent.name, outcome: Self.outcome(of: outcome))
                    return (agent, requestId, result)
                }
            }
            var collected: [(agent: AgentSummaryResponse, requestId: String?, result: ComputerResult)] = []
            for await item in group {
                collected.append(item)
            }
            return collected
        }
        // The attempt itself can show it (the open result `device_not_enrolled`
        // or a changed key): the waiting order then leaves the queue again.
        var results = decided
        for item in attempted {
            guard item.result.outcome == .waiting, Self.blocksDelivery(await secureState(item.agent)) else {
                results.append(item.result)
                continue
            }
            if let requestId = item.requestId {
                await orders.withdraw(requestId: requestId)
            }
            results.append(ComputerResult(agentId: item.agent.agent_id, name: item.agent.name, outcome: .refused(.notEnrolledHere)))
        }
        results.sort { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        var unpinned: Set<String> = []
        results += agents
            .filter { pins[$0.agent_id] == nil && $0.canUseSecureChannel && unpinned.insert($0.agent_id).inserted }
            .map { ComputerResult(agentId: $0.agent_id, name: $0.name, outcome: .notIncluded) }
            .sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }

        let linked = LinkedAgents(
            approvedByName: DeviceHello.cleanName(deviceName()),
            approvedByPlatform: DeviceHello.platformIOS,
            agents: results.compactMap { result in
                guard let key = pins[result.agentId] else { return nil }
                switch result.outcome {
                case .approved: return LinkedAgents.Agent(agentId: result.agentId, agentKey: DeviceLink.hex(key), order: .sent)
                case .carried:
                    guard let ticket = tickets[result.agentId] else { return nil }
                    return LinkedAgents.Agent(
                        agentId: result.agentId, agentKey: DeviceLink.hex(key), order: .ticket, ticket: ticket
                    )
                case .waiting: return LinkedAgents.Agent(agentId: result.agentId, agentKey: DeviceLink.hex(key), order: .queued)
                case .refused, .notIncluded: return nil
                }
            }
        )
        // Only an add order changes a computer before the new device has its keys.
        let ordered = results.contains { $0.outcome == .approved || $0.outcome == .waiting }
        let notDelivered = ordered ? DeviceApprovalCopy.notDelivered : DeviceApprovalCopy.ticketsNotDelivered
        let sealed: String
        do {
            sealed = try DeviceLink.seal(try linked.encoded(), secret: secret, linkId: code.linkId, deviceKey: newDeviceKey)
        } catch {
            return Self.sealFailed(results, message: notDelivered)
        }
        guard let userToken = userIdentityStore.getUserAccessToken() else {
            return Self.sealFailed(results, message: SecureEnrolment.Failure.signedOut.message)
        }
        do {
            try await centralAPI.putDeviceLink(
                userToken: userToken, linkId: code.linkId, request: DeviceLinkSealRequest(sealed: sealed)
            )
        } catch let error as APIError where error.code == 404 {
            return Self.sealFailed(results, message: DeviceApprovalCopy.linkGone)
        } catch let error as APIError where error.code == 409 {
            return Self.sealFailed(results, message: DeviceApprovalCopy.linkUsed)
        } catch {
            return Self.sealFailed(results, message: notDelivered)
        }
        return .done(results)
    }

    /// A ticket that did not reach the new device approved nothing. An add
    /// order that went out did.
    private static func sealFailed(_ results: [ComputerResult], message: String) -> Outcome {
        let rows = results.map { result in
            result.outcome == .carried
                ? ComputerResult(agentId: result.agentId, name: result.name, outcome: .refused(.ticketNotDelivered))
                : result
        }
        return .notDelivered(rows, message: message)
    }

    /// `200` or `201`: sent. No answer: queued. Any other answer leaves the
    /// computer out of the sealed value.
    private static func outcome(of order: SecureDeviceOrders.OrderOutcome) -> ComputerResult.Outcome {
        switch order {
        case .queued:
            return .waiting
        case .notSent:
            return .refused(.other(nil))
        case .queueFull:
            return .refused(.queueFull)
        case .agentOutdated:
            return .refused(.outdated)
        case .answered(let response):
            switch response.status {
            case 200, 201:
                return .approved
            case 404:
                return .refused(.outdated)
            default:
                let detail = Self.detail(of: response.body)
                switch (response.status, detail) {
                case (403, "browsers_refused"): return .refused(.browsersRefused)
                case (403, "browsers_cannot_approve"): return .refused(.browsersCannotApprove)
                case (409, "order_out_of_date"): return .refused(.orderOutOfDate)
                case (409, "device_removed_later"): return .refused(.removedLater)
                default: return .refused(.other(detail))
                }
            }
        }
    }

    private static func blocksDelivery(_ state: SecureChannelState) -> Bool {
        switch state {
        case .deviceRemoved, .keyChanged, .approvalPending, .approvalCarried, .approvalUnread, .approvalRefused: true
        default: false
        }
    }

    private static func detail(of body: Data) -> String? {
        (try? JSONSerialization.jsonObject(with: body) as? [String: Any])?["detail"] as? String
    }
}
