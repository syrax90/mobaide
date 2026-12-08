import Foundation
import Observation

/// The device list of the connected computer, read on its request channel:
/// who can use it, how each device was added, and the browser setting.
/// `secure_devices.changed` on the secure events connection reads it again.
@MainActor
@Observable
final class SecureDevicesModel {
    enum Availability: Equatable {
        /// No pinned key, or a state that blocks the connection: the
        /// encryption section above says why.
        case notSecured
        case offline
        case loading
        /// `404`: the computer runs a Mobaide from before device management.
        case outdated
        case failed(String)
        case loaded
    }

    private(set) var availability: Availability = .loading
    private(set) var devices: [SecureDeviceRecord] = []
    private(set) var refuseBrowsers = false
    private(set) var thisDevice: String?
    /// The value being saved: the switch shows it until the computer answers.
    private(set) var savingRefuseBrowsers: Bool?
    private(set) var removing: Set<String> = []
    var removeTarget: SecureDeviceRecord?
    var confirmBrowsersOff = false
    var message: String?
    /// A note that is not an error, for example a remove order that waits.
    var notice: String?

    let agentId: String?
    let agentName: String

    @ObservationIgnored private let orders: SecureDeviceOrders
    @ObservationIgnored private let status: SecureChannelStatus
    @ObservationIgnored private let agentRepository: AgentRepository
    @ObservationIgnored private var loadTask: Task<Void, Never>?

    init(container: AppContainer) {
        orders = container.secureDeviceOrders
        status = container.secureChannelStatus
        agentRepository = container.agentRepository
        agentId = container.tokenStore.getAgentId()
        agentName = agentId.flatMap { container.agentRepository.agent(id: $0)?.name } ?? VoiceInputModel.defaultAgentName
    }

    /// Only an encrypted computer has a device list that this device can read.
    var isSecured: Bool {
        guard let agentId else { return false }
        if case .encrypted = status.state(agentId: agentId, protocolVersion: agentRepository.agent(id: agentId)?.agent_protocol_version) {
            return true
        }
        return false
    }

    private var isOnline: Bool {
        agentId.flatMap { agentRepository.agent(id: $0)?.online } ?? false
    }

    var thisDeviceIsBrowser: Bool {
        devices.first { $0.device_key == thisDevice }?.platform == "web"
    }

    func isThisDevice(_ device: SecureDeviceRecord) -> Bool {
        device.device_key == thisDevice
    }

    /// "Added by pairing" or "Approved by" the device with that key in the same list.
    func origin(of device: SecureDeviceRecord) -> String {
        guard device.added_by == SecureDeviceRecord.addedByApproval else { return SecureDevicesCopy.addedByPairing }
        guard let key = device.approved_by, let approver = devices.first(where: { $0.device_key == key }) else {
            return SecureDevicesCopy.approvedByUnknown
        }
        return SecureDevicesCopy.approvedBy(approver.name)
    }

    /// One read at a time; a call during a read waits for it.
    func load() async {
        if let loadTask { return await loadTask.value }
        let task = Task { @MainActor in
            defer { self.loadTask = nil }
            await self.read()
        }
        loadTask = task
        await task.value
    }

    private func read() async {
        guard let agentId, isSecured else {
            availability = .notSecured
            return
        }
        guard isOnline else {
            availability = .offline
            return
        }
        if availability != .loaded {
            availability = .loading
        }
        do {
            let list = try await orders.deviceList(agentId: agentId)
            devices = list.devices.sorted { lhs, rhs in
                if (lhs.device_key == list.this_device) != (rhs.device_key == list.this_device) {
                    return lhs.device_key == list.this_device
                }
                return lhs.added_at < rhs.added_at
            }
            refuseBrowsers = list.refuse_browsers
            thisDevice = list.this_device
            availability = .loaded
        } catch let error as APIError where error.code == 404 {
            availability = .outdated
        } catch {
            if !isOnline {
                availability = .offline
            } else if availability != .loaded {
                availability = .failed(SecureDevicesCopy.loadFailed(ErrorText.message(for: error)))
            } else {
                message = SecureDevicesCopy.loadFailed(ErrorText.message(for: error))
            }
        }
    }

    /// Reads the list again on each notice of the computer.
    func observeChanges(_ events: AsyncStream<AgentEvent>) async {
        for await event in events {
            if case .secureDevicesChanged = event {
                await load()
            }
        }
    }

    /// The remove order goes through the order queue: with no answer, or an
    /// answer that keeps it, it waits until the computer is back.
    func confirmRemove(_ device: SecureDeviceRecord) {
        removeTarget = nil
        guard let agentId, !isThisDevice(device),
              let body = try? SecureDeviceOrders.removeOrderBody(deviceKey: device.device_key, orderedAt: Date())
        else { return }
        removing.insert(device.device_key)
        let online = isOnline
        Task {
            defer { self.removing.remove(device.device_key) }
            let outcome = await orders.order(
                agentId: agentId,
                path: SecureDeviceOrders.removePath,
                body: body,
                online: online
            )
            switch outcome {
            case .answered(let response) where (200...299).contains(response.status):
                devices.removeAll { $0.device_key == device.device_key }
            case .answered(let response):
                message = response.status == 404
                    ? SecureDevicesCopy.outdated
                    : SecureDevicesCopy.removeFailed(SecureDevicesCopy.refusedReason)
            case .queued:
                notice = SecureDevicesCopy.removeQueued(device.name)
            case .queueFull:
                message = SecureDevicesCopy.orderNotSaved
            case .notSent:
                message = SecureDevicesCopy.removeFailed(SecureDevicesCopy.notSavedReason)
            case .agentOutdated:
                message = SecureDevicesCopy.outdated
            }
            await load()
        }
    }

    /// The switch "Allow browsers" is the inverse of `refuse_browsers`. A browser
    /// that turns browsers off for itself is asked first.
    func setAllowBrowsers(_ allow: Bool) {
        guard savingRefuseBrowsers == nil else { return }
        if !allow, thisDeviceIsBrowser, !confirmBrowsersOff {
            confirmBrowsersOff = true
            return
        }
        confirmBrowsersOff = false
        save(refuseBrowsers: !allow)
    }

    func turnBrowsersOffConfirmed() {
        confirmBrowsersOff = false
        save(refuseBrowsers: true)
    }

    private func save(refuseBrowsers refuse: Bool) {
        guard let agentId else { return }
        savingRefuseBrowsers = refuse
        Task {
            do {
                refuseBrowsers = try await orders.setRefuseBrowsers(agentId: agentId, refuse)
            } catch {
                message = SecureDevicesCopy.settingFailed(ErrorText.message(for: error))
            }
            savingRefuseBrowsers = nil
        }
    }

    func clearMessage() {
        message = nil
        notice = nil
    }

    static func displayTime(_ iso: String?) -> String? {
        guard let date = CountdownView.parse(iso) else { return nil }
        return date.formatted(date: .abbreviated, time: .shortened)
    }
}
