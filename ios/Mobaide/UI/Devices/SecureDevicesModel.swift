import Foundation
import Observation

/// The device list of the connected computer, read on its request channel:
/// who can use it, how each device was added, the browser setting and the
/// mode.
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
    /// Strict mode of the computer. nil: an agent from before strict mode, and
    /// no switch.
    private(set) var strictMode: Bool?
    private(set) var savingStrictMode: Bool?
    /// The account's device list is being read for the question before strict mode.
    private(set) var checkingAccountDevices = false
    var strictConfirmation: StrictConfirmation?
    var confirmStrictOff = false
    private(set) var removing: Set<String> = []
    var removeTarget: SecureDeviceRecord?
    var confirmBrowsersOff = false
    var message: String?
    /// A note that is not an error, for example a remove order that waits.
    var notice: String?

    /// The question before strict mode turns on.
    struct StrictConfirmation: Equatable {
        /// The names of the account's devices that are not on this computer's
        /// list. nil: the account's list could not be read.
        let outsiders: [String]?
        /// The computer allows browsers: the question offers to refuse them in
        /// the same order.
        let offersRefuseBrowsers: Bool
        /// This computer's list has a browser.
        let browsersEnrolled: Bool
    }

    let agentId: String?
    let agentName: String

    @ObservationIgnored private let orders: SecureDeviceOrders
    @ObservationIgnored private let deviceRepository: DeviceRepository
    @ObservationIgnored private let status: SecureChannelStatus
    @ObservationIgnored private let agentRepository: AgentRepository
    @ObservationIgnored private var loadTask: Task<Void, Never>?

    convenience init(container: AppContainer) {
        self.init(
            orders: container.secureDeviceOrders,
            deviceRepository: container.deviceRepository,
            status: container.secureChannelStatus,
            agentRepository: container.agentRepository,
            agentId: container.tokenStore.getAgentId()
        )
    }

    init(
        orders: SecureDeviceOrders,
        deviceRepository: DeviceRepository,
        status: SecureChannelStatus,
        agentRepository: AgentRepository,
        agentId: String?
    ) {
        self.orders = orders
        self.deviceRepository = deviceRepository
        self.status = status
        self.agentRepository = agentRepository
        self.agentId = agentId
        agentName = agentId.flatMap { agentRepository.agent(id: $0)?.name } ?? VoiceInputModel.defaultAgentName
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
            strictMode = list.strict_mode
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

    /// Reads the list when the first agent list comes, and again each time
    /// the computer goes online or offline. `AgentRepository` is not observable,
    /// so a view that reads `online` is not drawn again when it changes.
    func observeOnline(_ lists: AsyncStream<[AgentSummaryResponse]>) async {
        var lastOnline: Bool?
        for await list in lists {
            let online = list.first { $0.agent_id == agentId }?.online ?? false
            guard online != lastOnline else { continue }
            lastOnline = online
            await load()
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
                online: online,
                deviceName: device.name
            )
            switch outcome {
            case .answered(let response) where (200...299).contains(response.status):
                devices.removeAll { $0.device_key == device.device_key }
            case .answered(let response):
                message = response.status == 404
                    ? SecureDevicesCopy.outdated
                    : SecureDevicesCopy.removeFailed(SecureDevicesCopy.refusedReason)
            case .queued:
                notice = SecureDevicesCopy.removalWaiting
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
                message = Self.settingFailure(error)
            }
            savingRefuseBrowsers = nil
        }
    }

    /// Turning strict mode on always asks first, with the devices of the
    /// account that lose access, and while browsers are allowed, whether to
    /// refuse them too. Turning it off asks too, and keeps browsers.
    func setStrictMode(_ on: Bool) {
        guard savingStrictMode == nil, !checkingAccountDevices, on != strictMode else { return }
        guard on else {
            confirmStrictOff = true
            return
        }
        checkingAccountDevices = true
        Task {
            let outsiders: [String]?
            do {
                outsiders = Self.devicesOutside(try await deviceRepository.listDevices(), enrolled: devices)
            } catch {
                outsiders = nil
            }
            checkingAccountDevices = false
            strictConfirmation = StrictConfirmation(
                outsiders: outsiders,
                offersRefuseBrowsers: !(savingRefuseBrowsers ?? refuseBrowsers),
                browsersEnrolled: devices.contains { $0.platform == "web" }
            )
        }
    }

    func turnStrictModeOnConfirmed(refuseBrowsers refuse: Bool = false) {
        strictConfirmation = nil
        save(strictMode: true, refuseBrowsers: refuse)
    }

    func turnStrictModeOffConfirmed() {
        confirmStrictOff = false
        guard savingStrictMode == nil, strictMode == true else { return }
        save(strictMode: false)
    }

    /// The names of the account's devices whose `device_id` is not on the
    /// list of the computer, compared without case. A blank ID on the list
    /// matches no device.
    static func devicesOutside(_ account: [DeviceResponse], enrolled: [SecureDeviceRecord]) -> [String] {
        let known = Set(enrolled.map { normalizedId($0.device_id) }.filter { !$0.isEmpty })
        return account
            .filter { !known.contains(normalizedId($0.device_id)) }
            .map { $0.name.flatMap { $0.isBlank ? nil : $0 } ?? SecureDevicesCopy.unnamedDevice }
    }

    private static func normalizedId(_ id: String) -> String {
        id.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// Like the browser setting, the order is not queued: on a failure the
    /// switches go back and the reason shows.
    private func save(strictMode on: Bool, refuseBrowsers refuse: Bool = false) {
        guard let agentId else { return }
        savingStrictMode = on
        if refuse { savingRefuseBrowsers = true }
        Task {
            do {
                let answer = try await orders.setStrictMode(agentId: agentId, on, refuseBrowsers: refuse)
                strictMode = answer.strictMode
                if let refused = answer.refuseBrowsers { refuseBrowsers = refused }
            } catch {
                message = Self.settingFailure(error)
            }
            savingStrictMode = nil
            if refuse { savingRefuseBrowsers = nil }
        }
    }

    /// The text of a settings change that failed. A `detail` that is a wire
    /// code (`invalid_settings`) is not shown.
    private static func settingFailure(_ error: any Error) -> String {
        guard let apiError = error as? APIError, let detail = ConflictDetail.stringOrNil(from: apiError.errorBody) else {
            return SecureDevicesCopy.settingFailed(ErrorText.message(for: error))
        }
        let isWireCode = !detail.isEmpty && detail.utf8.allSatisfy { byte in
            byte == UInt8(ascii: "_") || (UInt8(ascii: "a")...UInt8(ascii: "z")).contains(byte)
                || (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte)
        }
        return isWireCode ? SecureDevicesCopy.changeNotTaken : SecureDevicesCopy.settingFailed(detail)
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
