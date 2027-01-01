import SwiftUI

/// The devices of the connected computer, in its settings next to the
/// encryption section: who can use it, the browser setting, strict mode, and
/// the entry to approve a new device. Shown only while the computer is encrypted.
struct SecureDevicesSection: View {
    let container: AppContainer

    @State private var model: SecureDevicesModel
    @State private var approval: DeviceApprovalModel?
    @Environment(\.mobaideColors) private var colors

    init(container: AppContainer) {
        self.container = container
        _model = State(initialValue: SecureDevicesModel(container: container))
    }

    var body: some View {
        if model.isSecured {
            Section {
                content
            } header: {
                PixelSectionHeader(SecureDevicesCopy.header)
            }
            .pixelFormSection()
            .task { await model.observeOnline(container.agentRepository.agents()) }
            .task { await model.observeChanges(container.agentEventBus.events()) }
            .alert(
                SecureDevicesCopy.removeTitle,
                isPresented: Binding(
                    get: { model.removeTarget != nil },
                    set: { if !$0 { model.removeTarget = nil } }
                ),
                presenting: model.removeTarget
            ) { device in
                Button(SecureDevicesCopy.remove, role: .destructive) { model.confirmRemove(device) }
                Button(SecureChannelCopy.cancel, role: .cancel) { model.removeTarget = nil }
            } message: { device in
                Text(SecureDevicesCopy.removeMessage(
                    device: device.name, computer: model.agentName, strict: model.strictMode == true
                ))
            }
            .alert(
                SecureDevicesCopy.strictOnTitle,
                isPresented: Binding(
                    get: { model.strictConfirmation != nil },
                    set: { if !$0 { model.strictConfirmation = nil } }
                ),
                presenting: model.strictConfirmation
            ) { confirmation in
                Button(SecureDevicesCopy.turnOn, role: .destructive) {
                    model.turnStrictModeOnConfirmed(refuseBrowsers: confirmation.offersRefuseBrowsers)
                }
                if confirmation.offersRefuseBrowsers {
                    Button(SecureDevicesCopy.turnOnKeepBrowsers) { model.turnStrictModeOnConfirmed() }
                }
                Button(SecureChannelCopy.cancel, role: .cancel) { model.strictConfirmation = nil }
            } message: { confirmation in
                Text(strictOnMessage(confirmation))
            }
            .alert(SecureDevicesCopy.browserOffTitle, isPresented: $model.confirmBrowsersOff) {
                Button(SecureDevicesCopy.turnOff, role: .destructive) { model.turnBrowsersOffConfirmed() }
                Button(SecureChannelCopy.cancel, role: .cancel) {}
            } message: {
                Text(SecureDevicesCopy.browserOffSelf)
            }
            .sheet(
                isPresented: Binding(get: { approval != nil }, set: { if !$0 { approval = nil } }),
                onDismiss: { Task { await model.load() } }
            ) {
                if let approval {
                    DeviceApprovalSheet(model: approval) { self.approval = nil }
                }
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch model.availability {
        case .notSecured:
            EmptyView()
        case .offline:
            note(SecureDevicesCopy.offline)
        case .loading:
            note(SecureDevicesCopy.loading)
        case .outdated:
            note(SecureDevicesCopy.outdated)
        case .failed(let message):
            VStack(alignment: .leading, spacing: 8) {
                note(message, error: true)
                Button(SecureDevicesCopy.tryAgain) { Task { await model.load() } }
                    .buttonStyle(.pixelSmall)
            }
            .padding(.vertical, 4)
        case .loaded:
            ForEach(model.devices, id: \.device_key) { device in
                row(device)
            }
            browsersRow
            if model.strictMode != nil {
                strictRow
            }
            if let message = model.message {
                note(message, error: true)
                    .onTapGesture { model.clearMessage() }
            } else if let notice = model.notice {
                note(notice)
                    .onTapGesture { model.clearMessage() }
            }
            Button(SecureDevicesCopy.approveNew) { approval = container.makeDeviceApprovalModel() }
                .buttonStyle(.pixelSmall)
                .padding(.vertical, 4)
                .accessibilityIdentifier("secure_devices_approve")
        }
    }

    private func row(_ device: SecureDeviceRecord) -> some View {
        let isThis = model.isThisDevice(device)
        return HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(device.name)
                        .font(.body.weight(.semibold))
                        .foregroundStyle(colors.text)
                    if isThis {
                        PixelChip(SecureDevicesCopy.thisDevice, .filled)
                    }
                }
                Text("\(DeviceApprovalCopy.platformName(device.platform)) · \(model.origin(of: device))")
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
                Text(SecureDevicesModel.displayTime(device.last_seen_at).map(SecureDevicesCopy.lastSeen) ?? SecureDevicesCopy.notSeen)
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
            }
            Spacer(minLength: 0)
            if !isThis {
                Button(SecureDevicesCopy.remove, role: .destructive) { model.removeTarget = device }
                    .buttonStyle(.pixelSmallDanger)
                    .disabled(model.removing.contains(device.device_key))
                    .accessibilityIdentifier("secure_devices_remove")
            }
        }
        .padding(.vertical, 4)
    }

    private var browsersRow: some View {
        Toggle(isOn: Binding(
            get: { !(model.savingRefuseBrowsers ?? model.refuseBrowsers) },
            set: { model.setAllowBrowsers($0) }
        )) {
            VStack(alignment: .leading, spacing: 2) {
                Text(SecureDevicesCopy.allowBrowsers)
                Text(
                    model.strictMode == true
                        ? SecureDevicesCopy.allowBrowsersHint : SecureDevicesCopy.allowBrowsersHintCompatible
                )
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
            }
        }
        .disabled(model.savingRefuseBrowsers != nil)
        .padding(.vertical, 4)
        .accessibilityIdentifier("secure_devices_allow_browsers")
    }

    @ViewBuilder
    private var strictRow: some View {
        if model.strictMode == true {
            // Not a disabled toggle: that greys its label too, and the hint
            // says how to turn the mode off at the computer.
            HStack(spacing: 12) {
                strictLabel
                Spacer(minLength: 12)
                PixelCheckbox(isOn: true)
                    .opacity(0.55)
            }
            .padding(.vertical, 4)
            .accessibilityElement(children: .combine)
            .accessibilityValue("On")
            .accessibilityIdentifier("secure_devices_strict_mode")
        } else {
            Toggle(isOn: Binding(
                get: { model.savingStrictMode ?? false },
                set: { if $0 { model.askStrictMode() } }
            )) {
                strictLabel
            }
            .disabled(model.savingStrictMode != nil || model.checkingAccountDevices)
            .padding(.vertical, 4)
            .accessibilityIdentifier("secure_devices_strict_mode")
        }
    }

    private var strictLabel: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(SecureDevicesCopy.strictMode)
            Text(strictHint)
                .font(.caption)
                .foregroundStyle(colors.textMuted)
        }
    }

    private var strictHint: String {
        if model.checkingAccountDevices { return SecureDevicesCopy.checkingDevices }
        guard model.strictMode == true else { return SecureDevicesCopy.strictModeHint }
        let settings = container.agentSettingsRepository
        let previewsAllowed = settings.previewsStrictOffered && settings.settings?.previews?.allowed == true
        let hint = previewsAllowed ? SecureDevicesCopy.strictModeHintWithPreviews : SecureDevicesCopy.strictModeHint
        return hint + " " + SecureDevicesCopy.strictOffAtComputer
    }

    /// What strict mode takes from the previews of this computer; empty when it has none.
    private var strictPreviewsText: String {
        let settings = container.agentSettingsRepository
        guard settings.offersPreviewsSetting else { return "" }
        return " " + (settings.previewsStrictOffered
            ? SecureDevicesCopy.strictPreviewsNeedConsent : SecureDevicesCopy.strictPreviewsStop)
    }

    private func strictOnMessage(_ confirmation: SecureDevicesModel.StrictConfirmation) -> String {
        let message = SecureDevicesCopy.strictOnMessage(outsiders: confirmation.outsiders, computer: model.agentName)
            + strictPreviewsText
            + " " + SecureDevicesCopy.strictOffAtComputer
        guard confirmation.offersRefuseBrowsers else { return message }
        return message + " " + SecureDevicesCopy.strictOnBrowsers(enrolled: confirmation.browsersEnrolled)
    }

    private func note(_ text: String, error: Bool = false) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(error ? colors.danger : colors.textMuted)
    }
}
