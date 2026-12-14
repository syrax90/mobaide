import SwiftUI

/// Device list (Android `DevicesScreen`): list + revoke with a per-row
/// confirmation, optimistic removal, and a badge on the current device.
struct DevicesScreen: View {
    @Environment(\.appContainer) private var container

    var body: some View {
        if let container {
            DevicesContent(container: container)
        }
    }
}

private struct DevicesContent: View {
    @State private var model: DevicesModel
    @State private var toast: ToastMessage?
    @State private var approval: DeviceApprovalModel?
    @State private var link: DeviceLinkModel?
    private let container: AppContainer

    init(container: AppContainer) {
        self.container = container
        _model = State(initialValue: DevicesModel(
            deviceRepository: container.deviceRepository,
            deviceIdentityStore: container.deviceIdentityStore,
            secureOrders: container.secureDeviceOrders,
            agentList: { [agentRepository = container.agentRepository] in agentRepository.currentAgents },
            refreshAgents: { [agentRepository = container.agentRepository] in try? await agentRepository.refreshAgents() },
            // Unreadable keys count as no pin, as on Android and web: each
            // secure-capable computer is then reported as not reached.
            pinnedAgentIds: { [keyring = container.secureChannelKeyring] in
                Set(((try? keyring.pinnedAgentKeys()) ?? [:]).keys)
            },
            queuedOrders: { [keyring = container.secureChannelKeyring, queue = container.secureOrderQueue] in
                keyring.userId.flatMap { try? queue.allEntries(userId: $0) } ?? []
            }
        ))
    }

    var body: some View {
        content
            .sheet(isPresented: Binding(get: { approval != nil }, set: { if !$0 { approval = nil } })) {
                if let approval {
                    DeviceApprovalSheet(model: approval) { self.approval = nil }
                }
            }
            .sheet(isPresented: Binding(get: { link != nil }, set: { if !$0 { closeLink() } })) {
                if let link {
                    DeviceLinkSheet(model: link) { closeLink() }
                }
            }
            .sheet(
                isPresented: Binding(
                    get: { model.removalReport != nil },
                    set: { if !$0 { model.removalReport = nil } }
                )
            ) {
                if let report = model.removalReport {
                    RemovalReportSheet(report: report) { model.removalReport = nil }
                }
            }
            .navigationTitle("My devices")
            .navigationBarTitleDisplayMode(.inline)
            .refreshable { await model.refresh() }
            .task { await model.refresh() }
            .task { await model.observeWaitingOrders(container.secureOrderQueue.queueChanges()) }
            .task { await model.observeWaitingOrders(container.agentRepository.agents()) }
            .task(id: model.waitingOrders) { await model.expireWaitingOrders() }
            .alert(
                "Revoke device?",
                isPresented: Binding(
                    get: { model.revokeTarget != nil },
                    set: { if !$0 { model.revokeTarget = nil } }
                ),
                presenting: model.revokeTarget
            ) { device in
                Button("Revoke", role: .destructive) { model.confirmRevoke(device) }
                Button("Cancel", role: .cancel) { model.revokeTarget = nil }
            } message: { device in
                if model.isCurrent(device) {
                    Text("Revoking this device signs you out right away. You can sign back in afterwards. Every agent paired with it is signed out too.")
                } else {
                    Text("\(device.name ?? device.device_id) will be signed out right away. Every agent paired with it is signed out too.")
                }
            }
            .toast($toast)
            .onChange(of: model.message) { _, newValue in
                if let newValue {
                    toast = ToastMessage(text: newValue)
                    model.clearMessage()
                }
            }
    }

    private func startApproval() {
        approval = container.makeDeviceApprovalModel()
    }

    private func startLink() {
        let link = container.makeDeviceLinkModel()
        self.link = link
        link.start()
    }

    private func closeLink() {
        link?.cancel()
        link = nil
    }

    @ViewBuilder
    private var content: some View {
        if model.isEmpty {
            if model.isLoading {
                LoadingIndicator()
                    .pixelScreenBackground()
            } else {
                ScrollView {
                    VStack(spacing: 16) {
                        PixelEmptyState("No devices yet", systemImage: "iphone", description: "Pair an agent to register this device.")
                        if model.removalSending {
                            RemovalSendingRow()
                                .pixelCard()
                        }
                        DeviceApprovalEntries(onApprove: startApproval, onGetApproval: startLink)
                            .pixelCard()
                        if !model.waitingOrders.isEmpty {
                            WaitingOrdersSection(orders: model.waitingOrders)
                                .pixelCard()
                        }
                    }
                    .padding(16)
                }
                .pixelScreenBackground()
            }
        } else {
            List {
                if model.removalSending {
                    RemovalSendingRow()
                        .pixelCard()
                        .pixelListRow()
                }
                DeviceApprovalEntries(onApprove: startApproval, onGetApproval: startLink)
                    .pixelCard()
                    .pixelListRow()
                if !model.waitingOrders.isEmpty {
                    WaitingOrdersSection(orders: model.waitingOrders)
                        .pixelCard()
                        .pixelListRow()
                }
                ForEach(model.devices, id: \.device_id) { device in
                    DeviceRow(device: device, isCurrent: model.isCurrent(device)) {
                        model.revokeTarget = device
                    }
                    .pixelCard(selected: model.isCurrent(device))
                    .pixelListRow()
                }
            }
            .pixelList()
        }
    }
}

/// The two sides of a device approval: this device approves a new one, or
/// another device approves this one.
private struct DeviceApprovalEntries: View {
    let onApprove: () -> Void
    let onGetApproval: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(DeviceApprovalCopy.devicesHint)
                .font(.caption)
                .foregroundStyle(colors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Button(DeviceApprovalCopy.title, action: onApprove)
                    .buttonStyle(.pixelSmall)
                    .accessibilityIdentifier("devices_approve_new")
                Button(DeviceLinkCopy.title, action: onGetApproval)
                    .buttonStyle(.pixelSmall)
                    .accessibilityIdentifier("devices_get_approval")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The orders that wait in the queue of this device, until each reaches its
/// computer: what, which computer, and since when.
private struct WaitingOrdersSection: View {
    let orders: [DevicesModel.WaitingOrder]

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(WaitingOrdersCopy.title)
                .sectionHeading()
            ForEach(orders) { order in
                row(order)
            }
            Text(WaitingOrdersCopy.note)
                .font(.caption)
                .foregroundStyle(colors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func row(_ order: DevicesModel.WaitingOrder) -> some View {
        let device = order.deviceName ?? WaitingOrdersCopy.unnamedDevice
        return HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: "clock")
                .foregroundStyle(colors.warning)
            VStack(alignment: .leading, spacing: 2) {
                Text(order.kind == .remove ? WaitingOrdersCopy.remove(device) : WaitingOrdersCopy.approve(device))
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(colors.text)
                Text(order.computerName ?? WaitingOrdersCopy.unknownComputer)
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
                Text(WaitingOrdersCopy.since(order.since.formatted(date: .numeric, time: .shortened)))
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Shown while the remove orders of a revoke go to the encrypted computers.
private struct RemovalSendingRow: View {
    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack(spacing: 10) {
            PixelLoadingBlock()
            Text(SecureDevicesCopy.removalSending)
                .font(.callout)
                .foregroundStyle(colors.textMuted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

/// The remove order to each encrypted computer after a revoke: removed,
/// waiting, not saved, or refused.
private struct RemovalReportSheet: View {
    let report: DevicesModel.RemovalReport
    let onClose: () -> Void

    @Environment(\.mobaideColors) private var colors

    private var allRemoved: Bool { report.allRemoved }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    Text(allRemoved ? SecureDevicesCopy.removalTitle : SecureDevicesCopy.removalPartialTitle)
                        .multilineTextAlignment(.center)
                        .font(MobaideTypography.dialogTitle)
                        .foregroundStyle(colors.accent)
                    Text(
                        allRemoved
                            ? SecureDevicesCopy.removalDetail(report.deviceName)
                            : SecureDevicesCopy.removalPendingDetail(report.deviceName)
                    )
                        .font(.callout)
                        .multilineTextAlignment(.center)
                        .foregroundStyle(colors.textMuted)
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(report.computers) { computer in
                            row(computer)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Button(DeviceApprovalCopy.done, action: onClose)
                        .buttonStyle(.pixelPrimary)
                }
                .padding()
            }
            .navigationBarTitleDisplayMode(.inline)
        }
        .pixelSheet()
        .presentationDetents([.medium, .large])
    }

    private func row(_ computer: DevicesModel.ComputerRemoval) -> some View {
        let (icon, tone, text): (String, Color, String) = switch computer.status {
        case .removed: ("checkmark.square.fill", colors.ok, SecureDevicesCopy.removalRemoved)
        case .waiting: ("clock", colors.warning, SecureDevicesCopy.removalWaiting)
        case .notSaved: ("xmark.square.fill", colors.danger, SecureDevicesCopy.removalNotSaved)
        case .notSent: ("xmark.square.fill", colors.danger, SecureDevicesCopy.removalNotSent)
        case .outdated: ("xmark.square.fill", colors.danger, SecureDevicesCopy.removalOutdated)
        case .refused: ("xmark.square.fill", colors.danger, SecureDevicesCopy.removalRefused)
        case .notPinned: ("xmark.square.fill", colors.danger, SecureDevicesCopy.removalNotPinned)
        }
        return HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: icon)
                .foregroundStyle(tone)
            VStack(alignment: .leading, spacing: 2) {
                Text(computer.name)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(colors.text)
                Text(text)
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct DeviceRow: View {
    let device: DeviceResponse
    let isCurrent: Bool
    let onRevoke: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(device.name ?? SecureDevicesCopy.unnamedDevice)
                        .font(.body.weight(.semibold))
                        .foregroundStyle(colors.text)
                    if isCurrent {
                        PixelChip("This device", .filled)
                    }
                }
                Text(device.device_id)
                    .font(MobaideTypography.code)
                    .foregroundStyle(colors.textMuted)
                    .lineLimit(1)
                Text("Added: \(Self.dateTime(device.created_at))")
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
                Text("Last seen: \(device.last_seen_at.map(Self.dateTime) ?? "—")")
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
            }
            Spacer(minLength: 0)
            Button("Revoke", role: .destructive, action: onRevoke)
                .buttonStyle(.pixelSmallDanger)
        }
    }

    private static func dateTime(_ iso: String) -> String {
        CountdownView.parse(iso)?.formatted(date: .numeric, time: .shortened) ?? iso
    }
}
