import SwiftUI

struct SecureChannelStateLine: View {
    let state: SecureChannelState

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Label {
            Text(SecureChannelCopy.line(state))
                .multilineTextAlignment(.leading)
        } icon: {
            Image(systemName: icon)
        }
        .font(.footnote)
        .foregroundStyle(color)
        .accessibilityIdentifier("secure_channel_state")
    }

    private var icon: String {
        switch state {
        case .encrypted: "lock.fill"
        case .approvalPending, .approvalCarried: "hourglass"
        case .notEnrolled, .updateComputer, .deviceRemoved, .keyChanged, .securedByOtherAccount, .keysUnreadable,
             .browsersRefused, .approvalUnread, .approvalRefused:
            "lock.slash"
        }
    }

    private var color: Color {
        switch state {
        case .encrypted: colors.ok
        case .approvalPending, .approvalCarried, .approvalUnread: colors.warning
        case .notEnrolled, .updateComputer, .deviceRemoved, .keyChanged, .securedByOtherAccount, .keysUnreadable,
             .browsersRefused, .approvalRefused:
            colors.danger
        }
    }
}

/// The two steps that enrol this device with a computer.
struct SecureChannelSteps: View {
    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(SecureChannelCopy.stepRun)
            Text(SecureChannelCopy.stepScan)
        }
        .font(.footnote)
        .foregroundStyle(colors.text)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The text under the state line: the steps, or what else the user can do.
struct SecureChannelDetail: View {
    let state: SecureChannelState

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        switch state {
        case .deviceRemoved, .securedByOtherAccount:
            SecureChannelSteps()
        case .encrypted, .keyChanged, .browsersRefused, .approvalPending, .approvalUnread, .approvalRefused,
             .notEnrolled:
            if let detail = SecureChannelCopy.detail(state) {
                Text(detail)
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        case .updateComputer, .keysUnreadable, .approvalCarried:
            EmptyView()
        }
    }
}

/// The action of a state: the scanner for a new code, or a new read of the
/// keys. A device that is not enrolled gets the approval of another device
/// first, when `onApprove` is set.
struct SecureChannelActionButton: View {
    let state: SecureChannelState
    let onSecure: () -> Void
    let onRetry: () -> Void
    var onApprove: (() -> Void)?

    var body: some View {
        if state == .notEnrolled, let onApprove {
            ChipFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                Button(SecureChannelCopy.approveFromDevice, action: onApprove)
                    .buttonStyle(.pixelSmallPrimary)
                    .accessibilityIdentifier("secure_channel_approve")
                Button(SecureChannelCopy.secureAction, action: onSecure)
                    .buttonStyle(.pixelSmall)
                    .accessibilityIdentifier("secure_channel_action")
            }
        } else if state == .keysUnreadable {
            Button(SecureChannelCopy.tryAgain, action: onRetry)
                .buttonStyle(.pixelSmall)
        } else if state.offersEnrolment {
            // "Secure this computer" opens both ways in: a code, or an
            // approval from another device.
            Button(
                state == .notEnrolled ? SecureChannelCopy.secureAction : SecureChannelCopy.scanCode,
                action: onSecure
            )
                .buttonStyle(.pixelSmall)
                .accessibilityIdentifier("secure_channel_action")
        }
    }
}

/// The first content of the pairing sheet when the user chose "Secure this
/// computer": an approval from another device, or the steps and the scanner.
struct SecureChannelIntroView: View {
    let agentName: String?
    let onScan: () -> Void
    var onApproveFromDevice: (() -> Void)?
    let onCancel: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "lock.shield")
                .font(.system(size: 44))
                .foregroundStyle(colors.accent)
            Text(SecureChannelCopy.secureAction)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            if let agentName {
                Text(agentName)
                    .font(.callout)
                    .foregroundStyle(colors.textMuted)
            }
            if let onApproveFromDevice {
                Text(SecureChannelCopy.approvalHint)
                    .font(.footnote)
                    .foregroundStyle(colors.text)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Button(SecureChannelCopy.approveFromDevice, action: onApproveFromDevice)
                    .buttonStyle(.pixelPrimary)
                    .accessibilityIdentifier("secure_channel_approve_from_device")
                Text(SecureChannelCopy.codeTitle)
                    .sectionHeading()
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, 8)
            }
            SecureChannelSteps()
            HStack(spacing: 12) {
                Button(SecureChannelCopy.cancel, role: .cancel, action: onCancel)
                    .buttonStyle(.pixel)
                if onApproveFromDevice == nil {
                    scanButton.buttonStyle(.pixelPrimary)
                } else {
                    scanButton.buttonStyle(.pixel)
                }
            }
            .padding(.top, 4)
        }
    }
}

extension SecureChannelIntroView {
    private var scanButton: some View {
        Button(SecureChannelCopy.scanCode, action: onScan)
            .accessibilityIdentifier("secure_channel_scan")
    }
}

/// The question before a new key replaces the pinned key of a computer: both
/// fingerprints, then Cancel or Replace. Shared by pairing and device approval.
struct SecureKeyReplacementView: View {
    let name: String
    let savedFingerprint: String
    let newFingerprint: String
    let onCancel: () -> Void
    let onReplace: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 32))
                .foregroundStyle(colors.warning)
            Text(SecureChannelCopy.replaceTitle)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
                .multilineTextAlignment(.center)
            Text(name)
                .font(.callout.weight(.semibold))
                .foregroundStyle(colors.text)
            VStack(alignment: .leading, spacing: 8) {
                fingerprintRow(SecureChannelCopy.savedKeyLabel, savedFingerprint)
                fingerprintRow(SecureChannelCopy.newKeyLabel, newFingerprint)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Text(SecureChannelCopy.replaceDetail)
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(colors.textMuted)
            HStack(spacing: 12) {
                Button(SecureChannelCopy.cancel, role: .cancel, action: onCancel)
                    .buttonStyle(.pixel)
                Button(SecureChannelCopy.replaceConfirm, action: onReplace)
                    .buttonStyle(.pixelDanger)
            }
            .padding(.top, 4)
        }
    }

    private func fingerprintRow(_ label: String, _ fingerprint: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label)
                .font(.caption)
                .foregroundStyle(colors.textMuted)
            Text(fingerprint)
                .font(MobaideTypography.code)
                .foregroundStyle(colors.text)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}

/// The fingerprint of the pinned key, collapsed until the user opens it: its 64
/// hex digits take much room, and the scanned code already proved the key.
struct SecureChannelFingerprint: View {
    let fingerprint: String

    @State private var expanded = false
    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            // Plain style: in a List row, default-style buttons all fire on any tap.
            Button {
                expanded.toggle()
            } label: {
                HStack(spacing: 8) {
                    Text(SecureChannelCopy.fingerprintLabel)
                        .font(.footnote)
                        .foregroundStyle(colors.text)
                    Spacer(minLength: 8)
                    Image(systemName: expanded ? "chevron.down" : "chevron.right")
                        .foregroundStyle(colors.textMuted)
                        .accessibilityHidden(true)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(expanded ? "Expanded" : "Collapsed")
            .accessibilityIdentifier("secure_channel_fingerprint_toggle")
            if expanded {
                Text(SecureChannelCopy.fingerprintHint)
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                Text(fingerprint)
                    .font(MobaideTypography.code)
                    .foregroundStyle(colors.text)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("secure_channel_fingerprint")
            }
        }
    }
}

/// The secure channel of the connected computer, in its settings: the state,
/// what it means, the fingerprint of the pinned key (collapsed), and the action.
struct SecureChannelSection: View {
    let container: AppContainer

    var body: some View {
        if let agentId = container.tokenStore.getAgentId() {
            let state = container.secureChannelStatus.state(
                agentId: agentId,
                protocolVersion: container.agentRepository.agent(id: agentId)?.agent_protocol_version
            )
            Section {
                VStack(alignment: .leading, spacing: 8) {
                    SecureChannelStateLine(state: state)
                    SecureChannelDetail(state: state)
                    if let fingerprint = state.fingerprint {
                        SecureChannelFingerprint(fingerprint: fingerprint)
                    }
                    SecureChannelActionButton(
                        state: state,
                        onSecure: { container.secureChannelStatus.requestAccess(.secure(agentId: agentId)) },
                        onRetry: { container.secureChannelStatus.retry() },
                        onApprove: { container.secureChannelStatus.requestAccess(.approval) }
                    )
                }
                .padding(.vertical, 4)
            } header: {
                PixelSectionHeader("Encryption")
            }
            .pixelFormSection()
        }
    }
}

/// Shown where the connection of the connected computer is in use, while a
/// secure channel state blocks it. Renders nothing in every other state.
struct SecureChannelBlockBanner: View {
    let container: AppContainer

    var body: some View {
        if let state = container.connectedAgentSecureBlock {
            Group {
                // An approval on its way to the computer is a wait, not a fault.
                if case .approvalCarried = state {
                    notice(state).pixelInfoBanner()
                } else {
                    notice(state).pixelDangerPanel()
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
        }
    }

    private func notice(_ state: SecureChannelState) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            SecureChannelStateLine(state: state)
            SecureChannelDetail(state: state)
            SecureChannelActionButton(
                state: state,
                onSecure: {
                    if let agentId = container.tokenStore.getAgentId() {
                        container.secureChannelStatus.requestAccess(.secure(agentId: agentId))
                    }
                },
                onRetry: { container.secureChannelStatus.retry() },
                onApprove: { container.secureChannelStatus.requestAccess(.approval) }
            )
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Shows the notice in place of a screen that needs the connected computer,
/// while a secure channel state blocks it. The screen is built again when the
/// computer takes this device, so its `.task`s load it then.
private struct SecureChannelGate: ViewModifier {
    let container: AppContainer
    let title: String
    let closeSheets: () -> Void

    func body(content: Content) -> some View {
        gated(content)
            .onChange(of: container.connectedAgentSecureBlock != nil, initial: true) { _, blocked in
                if blocked { closeSheets() }
            }
    }

    @ViewBuilder
    private func gated(_ content: Content) -> some View {
        if container.connectedAgentSecureBlock != nil {
            ScrollView {
                SecureChannelBlockBanner(container: container)
            }
            .pixelScreenBackground()
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
        } else {
            content
        }
    }
}

extension View {
    /// `closeSheets` clears the state of each sheet that the screen presents. The
    /// gate takes the sheet down but not its state, so it would open again when
    /// the access returns, and the pairing sheet that gave it could not close.
    /// SwiftUI resets dialogs and alerts itself.
    func secureChannelGate(
        _ container: AppContainer,
        title: String,
        closeSheets: @escaping () -> Void = {}
    ) -> some View {
        modifier(SecureChannelGate(container: container, title: title, closeSheets: closeSheets))
    }
}

extension AppContainer {
    /// The secure channel state of the connected computer when it blocks the
    /// connection, else nil.
    var connectedAgentSecureBlock: SecureChannelState? {
        // Before the first read of the key store, no pin says nothing.
        guard secureChannelStatus.isReady, let agentId = tokenStore.getAgentId() else { return nil }
        let state = secureChannelStatus.state(
            agentId: agentId,
            protocolVersion: agentRepository.agent(id: agentId)?.agent_protocol_version
        )
        return state.isBlocking ? state : nil
    }

    /// The text of a "no connection" chip: the blocking state when there is one.
    func reconnectingText(_ fallback: String = "Reconnecting…") -> String {
        connectedAgentSecureBlock.map(SecureChannelCopy.line) ?? fallback
    }
}
