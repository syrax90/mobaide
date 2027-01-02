import SwiftUI

/// The texts of removing an agent and of pairing it again; the same words as
/// on Android and, for what it offers, the web.
enum AgentRemovalCopy {
    static let title = "Remove agent?"
    static let remove = "Remove"
    static let uninstallCommand = "mobaide-agent uninstall"
    static let staysInstalled = "Mobaide stays installed on the computer. "
        + "To uninstall it too, run this on the computer:"
    static let alsoUninstall = "Also uninstall Mobaide from this computer"
    static let alsoUninstallHint = "This device sends the order to the computer. The agent stops and deletes itself."
    static let uninstallingNow = "Uninstalling Mobaide from the computer…"
    static let removingNow = "Removing…"

    static func text(_ name: String) -> String {
        "Removes “\(name)” and all of its data from your account."
    }

    static func uninstalling(_ name: String) -> String { "“\(name)” is uninstalling Mobaide." }

    /// The computer took the order, and the relay did not take the removal.
    static func stillInAccount(_ name: String) -> String {
        "“\(name)” is uninstalling Mobaide, but it is still in your account. Remove it again."
    }

    /// The uninstall order got no `2xx`: nothing was removed.
    static func uninstallFailed(_ name: String, error: any Error) -> String {
        // The answer can get lost after the computer took the order. The app
        // itself makes a 503 when the link closes and a 504 when no answer comes.
        guard let apiError = error as? APIError, apiError.code != 503, apiError.code != 504 else {
            return "The computer did not confirm the uninstall, so “\(name)” is still in your account. "
                + "If it stays offline, remove it here."
        }
        return "Mobaide was not uninstalled, and nothing was removed: “\(name)” is still in your account. "
            + uninstallRefusal(apiError)
    }

    private static func uninstallRefusal(_ apiError: APIError) -> String {
        let detail = ConflictDetail.stringOrNil(from: apiError.errorBody) ?? ""
        if apiError.code == 409, detail == "not_installed" { return "Mobaide runs there without an installation." }
        if apiError.code == 404 { return SecureChannelCopy.approvalUnread }
        // A code such as `browsers_cannot_uninstall` is not a text for the user.
        if detail.wholeMatch(of: /[a-z_]*/) != nil { return "The computer refused the order." }
        return withFullStop(detail)
    }

    private static func withFullStop(_ text: String) -> String {
        text.hasSuffix(".") ? text : text + "."
    }

    static let pairAgainTitle = "Pair again at the computer"
    static let pairAgainCommand = "mobaide-agent re-pair"
    static let pairAgainNext = "Then scan the code that it shows, or paste the code line."

    static func pairAgainText(_ name: String) -> String {
        "Do this when “\(name)” can no longer connect to your account. On that computer, run:"
    }
}

/// Confirms removing an agent from the account. A computer that takes the
/// order of this device can also uninstall Mobaide first; for every other one
/// the sheet names the command to run there. A sheet, because an alert cannot
/// host the checkbox, the command and the error.
struct RemoveAgentSheet: View {
    let removal: AgentRemoval
    let onConfirm: (_ uninstall: Bool) -> Void
    let onCancel: () -> Void

    @State private var wantsUninstall = true
    @Environment(\.mobaideColors) private var colors

    private var uninstall: Bool { removal.canUninstall && wantsUninstall }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text(AgentRemovalCopy.title)
                    .font(MobaideTypography.dialogTitle)
                    .foregroundStyle(colors.accent)
                Text(AgentRemovalCopy.text(removal.agentName))
                    .font(.callout)
                    .foregroundStyle(colors.textMuted)
                if removal.canUninstall {
                    Toggle(isOn: $wantsUninstall) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(AgentRemovalCopy.alsoUninstall)
                            Text(AgentRemovalCopy.alsoUninstallHint)
                                .font(.footnote)
                                .foregroundStyle(colors.textMuted)
                        }
                    }
                    .disabled(removal.working)
                    .accessibilityIdentifier("remove_agent_uninstall_checkbox")
                }
                if !uninstall {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(AgentRemovalCopy.staysInstalled)
                            .font(.callout)
                            .foregroundStyle(colors.textMuted)
                        CopyableCodeBlock(label: "Uninstall command", code: AgentRemovalCopy.uninstallCommand, singleLine: false)
                            .accessibilityIdentifier("remove_agent_uninstall_command")
                    }
                }
                if removal.working {
                    HStack(spacing: 8) {
                        PixelLoadingBlock()
                        Text(uninstall ? AgentRemovalCopy.uninstallingNow : AgentRemovalCopy.removingNow)
                            .font(.footnote)
                            .foregroundStyle(colors.textMuted)
                    }
                }
                if let error = removal.error {
                    Text(error)
                        .font(.callout)
                        .foregroundStyle(colors.danger)
                        .accessibilityIdentifier("remove_agent_error")
                }
                VStack(spacing: 8) {
                    Button(AgentRemovalCopy.remove) { onConfirm(uninstall) }
                        .buttonStyle(.pixelDangerBlock)
                        .accessibilityIdentifier("remove_agent_confirm")
                    Button("Cancel", role: .cancel, action: onCancel)
                        .buttonStyle(.pixelBlock)
                }
                .disabled(removal.working)
                .padding(.top, 4)
            }
            .padding(20)
        }
        .pixelSheet()
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(removal.working)
        .onChange(of: removal.error) { _, error in
            if let error {
                AccessibilityNotification.Announcement(error).post()
            }
        }
    }
}

/// How to give an agent new credentials: the computer makes them, and its
/// code pairs it again. The first content of the pairing sheet.
struct PairAgainIntroView: View {
    let agentName: String
    let onScan: () -> Void
    let onCancel: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "arrow.triangle.2.circlepath")
                .font(.system(size: 40))
                .foregroundStyle(colors.accent)
            Text(AgentRemovalCopy.pairAgainTitle)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
                .multilineTextAlignment(.center)
            Text(AgentRemovalCopy.pairAgainText(agentName))
                .font(.callout)
                .foregroundStyle(colors.text)
                .frame(maxWidth: .infinity, alignment: .leading)
            CopyableCodeBlock(label: "Pairing command", code: AgentRemovalCopy.pairAgainCommand, singleLine: false)
                .accessibilityIdentifier("pair_again_command")
            Text(AgentRemovalCopy.pairAgainNext)
                .font(.callout)
                .foregroundStyle(colors.text)
                .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 12) {
                Button(SecureChannelCopy.cancel, role: .cancel, action: onCancel)
                    .buttonStyle(.pixel)
                Button(SecureChannelCopy.scanCode, action: onScan)
                    .buttonStyle(.pixelPrimary)
                    .accessibilityIdentifier("pair_again_scan")
            }
            .padding(.top, 4)
        }
    }
}

#Preview("Remove agent, uninstall") {
    RemoveAgentSheet(
        removal: AgentRemoval(agentId: "a1", agentName: "workstation", canUninstall: true),
        onConfirm: { _ in },
        onCancel: {}
    )
}

#Preview("Remove agent, dark") {
    RemoveAgentSheet(
        removal: AgentRemoval(agentId: "a1", agentName: "workstation", canUninstall: false),
        onConfirm: { _ in },
        onCancel: {}
    )
    .preferredColorScheme(.dark)
}

#Preview("Pair again") {
    PairAgainIntroView(agentName: "workstation", onScan: {}, onCancel: {})
        .padding()
}
