import SwiftUI

/// The new device's sheet: the approval code as a QR and as text, the
/// countdown, then the result.
struct DeviceLinkSheet: View {
    let model: DeviceLinkModel
    let onClose: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                DeviceLinkFlowView(model: model, onClose: onClose)
                    .padding()
            }
            .navigationTitle(DeviceLinkCopy.title)
            .navigationBarTitleDisplayMode(.inline)
        }
        .pixelSheet()
        .presentationDetents([.large])
        .interactiveDismissDisabled(model.isBusy)
    }
}

struct DeviceLinkFlowView: View {
    let model: DeviceLinkModel
    let onClose: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        switch model.step {
        case .starting:
            progress(DeviceLinkCopy.starting)
        case .showing(let text, let expiresAt):
            showing(text: text, expiresAt: expiresAt)
        case .expired:
            message(
                icon: "clock.badge.exclamationmark",
                tone: colors.warning,
                title: DeviceLinkCopy.expired,
                detail: nil,
                primary: (DeviceLinkCopy.newCode, { model.newCode() })
            )
        case .applying:
            progress(DeviceLinkCopy.applying)
        case .confirmReplacement(let computer, let saved, let new):
            SecureKeyReplacementView(
                name: computer,
                savedFingerprint: saved,
                newFingerprint: new,
                onCancel: { model.answerReplacement(false) },
                onReplace: { model.answerReplacement(true) }
            )
        case .done(let result):
            done(result)
        case .failed(let reason):
            message(
                icon: "exclamationmark.triangle.fill",
                tone: colors.warning,
                title: DeviceLinkCopy.title,
                detail: reason,
                primary: (DeviceLinkCopy.newCode, { model.newCode() })
            )
        }
    }

    private func progress(_ text: String) -> some View {
        VStack(spacing: 16) {
            PixelLoadingBlock(width: 10, height: 18)
            Text(text)
                .font(.headline)
                .foregroundStyle(colors.text)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 24)
    }

    private func showing(text: String, expiresAt: Date) -> some View {
        VStack(spacing: 16) {
            Text(DeviceLinkCopy.instructions)
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(colors.text)
            QrCodeImage(text: text, label: DeviceLinkCopy.codeLabel)
                .frame(maxWidth: 280)
                .accessibilityIdentifier("device_link_qr")
            CopyableCodeBlock(label: DeviceLinkCopy.codeLabel, code: text, isSensitive: true)
                .accessibilityIdentifier("device_link_code")
            TimelineView(.periodic(from: .now, by: 1)) { context in
                Text(DeviceLinkCopy.expiresIn(Int(expiresAt.timeIntervalSince(context.date).rounded())))
                    .font(.footnote)
                    .monospacedDigit()
                    .foregroundStyle(colors.textMuted)
            }
            HStack(spacing: 8) {
                PixelLoadingBlock()
                Text(DeviceLinkCopy.waiting)
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
            }
            Button(SecureChannelCopy.cancel, role: .cancel, action: onClose)
                .buttonStyle(.pixel)
        }
    }

    /// Counts only the computers that this device can use now: a computer
    /// whose approval is still queued is not one of them yet. With none, the
    /// reason is the result.
    private func headline(_ result: DeviceLinkModel.Result) -> String {
        if result.shared == 0 { return DeviceLinkCopy.noComputers(result.approvedBy) }
        if result.usableNow > 0 { return DeviceLinkCopy.canUse(result.usableNow) }
        if !result.waiting.isEmpty { return DeviceLinkCopy.allQueued(result.approvedBy) }
        return DeviceLinkCopy.pinFailed(result.notSaved)
    }

    private func done(_ result: DeviceLinkModel.Result) -> some View {
        VStack(spacing: 16) {
            Image(systemName: result.usableNow > 0 ? "lock.fill" : "lock.open")
                .font(.system(size: 44))
                .foregroundStyle(result.usableNow > 0 ? colors.ok : colors.warning)
            Text(DeviceLinkCopy.doneTitle)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            Text(headline(result))
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(colors.text)
            if result.usableNow > 0, !result.waiting.isEmpty {
                Text(DeviceLinkCopy.stillToReach(result.waiting.count, approvedBy: result.approvedBy))
                    .font(.footnote)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(colors.warning)
            }
            if result.usableNow == 0, !result.waiting.isEmpty {
                Text(DeviceLinkCopy.waitingNote(result.waiting))
                    .font(.footnote)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(colors.textMuted)
            }
            if !result.notSaved.isEmpty, result.usableNow > 0 || !result.waiting.isEmpty {
                Text(DeviceLinkCopy.pinFailed(result.notSaved))
                    .font(.footnote)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(colors.danger)
            }
            Button(DeviceApprovalCopy.done, action: onClose)
                .buttonStyle(.pixelPrimary)
        }
    }

    private func message(
        icon: String,
        tone: Color,
        title: String,
        detail: String?,
        primary: (String, () -> Void)
    ) -> some View {
        VStack(spacing: 16) {
            Image(systemName: icon)
                .font(.system(size: 40))
                .foregroundStyle(tone)
            Text(title)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
                .multilineTextAlignment(.center)
            if let detail {
                Text(detail)
                    .font(.callout)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(colors.textMuted)
            }
            HStack(spacing: 12) {
                Button(DeviceApprovalCopy.close, role: .cancel, action: onClose)
                    .buttonStyle(.pixel)
                Button(primary.0, action: primary.1)
                    .buttonStyle(.pixelPrimary)
            }
            .padding(.top, 4)
        }
    }
}
