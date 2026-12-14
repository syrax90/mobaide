import Foundation
import Observation

/// Device list + revoke (Android `DevicesViewModel`). Revoke is optimistic on
/// iOS (the issue's acceptance criterion): the row is removed immediately and
/// re-inserted if the DELETE fails. The current device is matched against the
/// local `DeviceIdentityStore` id (the payload carries no `is_current`).
@MainActor
@Observable
final class DevicesModel {
    private(set) var devices: [DeviceResponse] = []
    private(set) var isLoading = false
    var revokeTarget: DeviceResponse?
    var message: String?
    /// What became of the remove order to each encrypted computer after a revoke.
    var removalReport: RemovalReport?
    /// The remove orders to the encrypted computers are on their way.
    private(set) var removalSending = false

    struct ComputerRemoval: Identifiable, Equatable {
        enum Status: Equatable {
            /// The computer answered with `2xx`.
            case removed
            /// The order waits in the queue until the computer is online.
            case waiting
            /// The queue is full: the order was not saved.
            case notSaved
            /// The computer runs a Mobaide that takes no device orders: the agent
            /// list says so, or the computer answered `404`.
            case outdated
            /// The computer answered with another status.
            case refused(status: Int)
            /// No pin or a store that cannot be read: nothing was sent.
            case notSent
            /// The computer can use the secure channel, and this device has
            /// no pinned key for it: no order went to it.
            case notPinned
        }

        let agentId: String
        let name: String
        let status: Status
        var id: String { agentId }
    }

    struct RemovalReport: Identifiable, Equatable {
        let id: String
        let deviceName: String
        let computers: [ComputerRemoval]

        var allRemoved: Bool { computers.allSatisfy { $0.status == .removed } }
    }

    /// One entry of the order queue of the signed-in account.
    struct WaitingOrder: Identifiable, Equatable {
        enum Kind: Equatable {
            case remove
            case approve
        }

        let id: String
        let kind: Kind
        let deviceName: String?
        /// The computer's name from the agent list; nil when it is not listed.
        let computerName: String?
        let since: Date
    }

    /// The order queue of the account, in queue order. Empty: no section.
    private(set) var waitingOrders: [WaitingOrder] = []

    let currentDeviceId: String

    private let deviceRepository: DeviceRepository
    private let secureOrders: SecureDeviceOrders?
    private let agentList: @MainActor () -> [AgentSummaryResponse]
    private let refreshAgents: @MainActor () async -> Void
    /// The agents with a pinned key under the signed-in account. nil: the keys cannot be read.
    private let pinnedAgentIds: @MainActor () -> Set<String>?
    /// The entries of the order queue of the signed-in account.
    private let queuedOrders: @MainActor () -> [SecureQueuedOrder]
    private let now: @Sendable () -> Date
    private let sleeper: any Sleeper

    init(
        deviceRepository: DeviceRepository,
        deviceIdentityStore: DeviceIdentityStore,
        secureOrders: SecureDeviceOrders? = nil,
        agentList: @escaping @MainActor () -> [AgentSummaryResponse] = { [] },
        refreshAgents: @escaping @MainActor () async -> Void = {},
        pinnedAgentIds: @escaping @MainActor () -> Set<String>? = { nil },
        queuedOrders: @escaping @MainActor () -> [SecureQueuedOrder] = { [] },
        now: @escaping @Sendable () -> Date = { Date() },
        sleeper: any Sleeper = ContinuousSleeper()
    ) {
        self.deviceRepository = deviceRepository
        self.currentDeviceId = deviceIdentityStore.getOrCreateDeviceId()
        self.secureOrders = secureOrders
        self.agentList = agentList
        self.refreshAgents = refreshAgents
        self.pinnedAgentIds = pinnedAgentIds
        self.queuedOrders = queuedOrders
        self.now = now
        self.sleeper = sleeper
    }

    var isEmpty: Bool { devices.isEmpty && !isLoading }

    func isCurrent(_ device: DeviceResponse) -> Bool {
        device.device_id == currentDeviceId
    }

    /// Reads the order queue again. An entry of another kind than an add or a
    /// remove order is not shown.
    func loadWaitingOrders() {
        let names = Dictionary(agentList().map { ($0.agent_id, $0.name) }, uniquingKeysWith: { first, _ in first })
        let orders = queuedOrders().compactMap { entry -> WaitingOrder? in
            let kind: WaitingOrder.Kind
            switch entry.path {
            case SecureDeviceOrders.removePath: kind = .remove
            case SecureDeviceOrders.devicesPath: kind = .approve
            default: return nil
            }
            return WaitingOrder(
                id: entry.request_id,
                kind: kind,
                deviceName: entry.device_name,
                computerName: names[entry.agent_id],
                since: entry.created_at
            )
        }
        if orders != waitingOrders {
            waitingOrders = orders
        }
    }

    /// The section follows the queue: each value of `changes` (a write of the
    /// queue, a new agent list) reads it again.
    func observeWaitingOrders<Change: Sendable>(_ changes: AsyncStream<Change>) async {
        loadWaitingOrders()
        for await _ in changes {
            loadWaitingOrders()
        }
    }

    /// Reads the queue again when its oldest entry grows too old for it, so
    /// that the row goes also when nothing else changes. The screen starts it
    /// again for each new list of waiting orders.
    func expireWaitingOrders() async {
        while let oldest = waitingOrders.map(\.since).min() {
            let left = oldest.addingTimeInterval(SecureOrderQueue.maxAge).timeIntervalSince(now())
            do {
                try await sleeper.sleep(for: .seconds(max(left, 0) + 1))
            } catch {
                return
            }
            if Task.isCancelled { return }
            loadWaitingOrders()
        }
    }

    func refresh() async {
        loadWaitingOrders()
        isLoading = true
        defer { isLoading = false }
        do {
            devices = try await deviceRepository.listDevices()
        } catch {
            message = "Failed to load devices: \(ErrorText.message(for: error))"
        }
    }

    func confirmRevoke(_ device: DeviceResponse) {
        revokeTarget = nil
        // The moment the user gave the order: `ordered_at` of the remove orders.
        let orderedAt = Date()
        let originalIndex = devices.firstIndex { $0.device_id == device.device_id }
        devices.removeAll { $0.device_id == device.device_id }
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.deviceRepository.revokeDevice(deviceId: device.device_id)
                // A refresh in flight during the DELETE may have re-added the
                // row from a pre-revoke server list; keep the revoked row gone.
                self.devices.removeAll { $0.device_id == device.device_id }
                // The encrypted computers of the account forget the device too.
                // An offline computer gets the order from the queue.
                if !self.isCurrent(device) {
                    self.removalSending = true
                    // A fresh list: a computer updated since the last read
                    // takes the order and is not refused as outdated.
                    await self.refreshAgents()
                    let agents = self.agentList()
                    let results = await self.secureOrders?.removeEverywhere(
                        deviceId: device.device_id, deviceName: device.name, agents: agents, orderedAt: orderedAt
                    ) ?? []
                    self.removalSending = false
                    let report = Self.report(
                        results, device: device, agents: agents, pinned: self.pinnedAgentIds()
                    )
                    if !report.computers.isEmpty {
                        self.removalReport = report
                    }
                }
            } catch {
                // Reinsert only the failed row — restoring a whole pre-revoke
                // snapshot could resurrect a device a concurrent revoke removed.
                if !self.devices.contains(where: { $0.device_id == device.device_id }) {
                    let target = min(originalIndex ?? self.devices.count, self.devices.count)
                    self.devices.insert(device, at: target)
                }
                self.message = "Failed to revoke device: \(ErrorText.message(for: error))"
            }
        }
    }

    func clearMessage() { message = nil }

    private static func report(
        _ results: [SecureDeviceOrders.AgentOrderResult],
        device: DeviceResponse,
        agents: [AgentSummaryResponse],
        pinned: Set<String>?
    ) -> RemovalReport {
        let names = Dictionary(agents.map { ($0.agent_id, $0.name) }, uniquingKeysWith: { first, _ in first })
        // No order goes to a computer without a pin: the report says so.
        var listed = Set(results.map(\.agentId))
        let notPinned = agents
            .filter { agent in
                guard let pinned, agent.canUseSecureChannel, !pinned.contains(agent.agent_id) else { return false }
                return listed.insert(agent.agent_id).inserted
            }
            .map { ComputerRemoval(agentId: $0.agent_id, name: $0.name, status: .notPinned) }
        let computers = notPinned + results.map { result in
            let status: ComputerRemoval.Status = switch result.outcome {
            case .answered(let response) where (200...299).contains(response.status): .removed
            case .answered(let response) where response.status == 404: .outdated
            case .answered(let response): .refused(status: response.status)
            case .queued: .waiting
            case .queueFull: .notSaved
            case .notSent: .notSent
            case .agentOutdated: .outdated
            }
            return ComputerRemoval(agentId: result.agentId, name: names[result.agentId] ?? result.agentId, status: status)
        }
        return RemovalReport(
            id: device.device_id,
            deviceName: device.name ?? device.device_id,
            computers: computers.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        )
    }
}
