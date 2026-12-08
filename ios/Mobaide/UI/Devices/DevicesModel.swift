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
    }

    let currentDeviceId: String

    private let deviceRepository: DeviceRepository
    private let secureOrders: SecureDeviceOrders?
    private let agentList: @MainActor () -> [AgentSummaryResponse]
    private let refreshAgents: @MainActor () async -> Void

    init(
        deviceRepository: DeviceRepository,
        deviceIdentityStore: DeviceIdentityStore,
        secureOrders: SecureDeviceOrders? = nil,
        agentList: @escaping @MainActor () -> [AgentSummaryResponse] = { [] },
        refreshAgents: @escaping @MainActor () async -> Void = {}
    ) {
        self.deviceRepository = deviceRepository
        self.currentDeviceId = deviceIdentityStore.getOrCreateDeviceId()
        self.secureOrders = secureOrders
        self.agentList = agentList
        self.refreshAgents = refreshAgents
    }

    var isEmpty: Bool { devices.isEmpty && !isLoading }

    func isCurrent(_ device: DeviceResponse) -> Bool {
        device.device_id == currentDeviceId
    }

    func refresh() async {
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
                if let secureOrders = self.secureOrders, !self.isCurrent(device) {
                    self.removalSending = true
                    // A fresh list: a computer updated since the last read
                    // takes the order and is not refused as outdated.
                    await self.refreshAgents()
                    let agents = self.agentList()
                    let results = await secureOrders.removeEverywhere(
                        deviceId: device.device_id, agents: agents, orderedAt: orderedAt
                    )
                    self.removalSending = false
                    if !results.isEmpty {
                        self.removalReport = Self.report(results, device: device, agents: agents)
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
        agents: [AgentSummaryResponse]
    ) -> RemovalReport {
        let names = Dictionary(agents.map { ($0.agent_id, $0.name) }, uniquingKeysWith: { first, _ in first })
        let computers = results.map { result in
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
