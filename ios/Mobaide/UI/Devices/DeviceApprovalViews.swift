import SwiftUI

/// The whole approval flow in one sheet: the scanner with its paste box,
/// then the steps.
struct DeviceApprovalSheet: View {
    let model: DeviceApprovalModel
    let onClose: () -> Void

    var body: some View {
        Group {
            if model.step == .scanning {
                QrScannerView(
                    title: DeviceApprovalCopy.scanTitle,
                    onScan: { model.onCode($0) },
                    onCancel: onClose
                )
            } else {
                NavigationStack {
                    ScrollView {
                        DeviceApprovalFlowView(model: model, onClose: onClose)
                            .padding()
                    }
                    .navigationBarTitleDisplayMode(.inline)
                }
                .pixelSheet()
                .presentationDetents([.large])
            }
        }
        .interactiveDismissDisabled(model.isBusy)
    }
}

struct DeviceApprovalFlowView: View {
    let model: DeviceApprovalModel
    let onClose: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        switch model.step {
        case .scanning:
            EmptyView()
        case .refused(let message):
            failure(message, canScanAgain: true)
        case .failed(let message):
            failure(message, canScanAgain: false)
        case .browserWarning(let code):
            browserWarning(code)
        case .confirm(let code):
            confirm(code)
        case .approving(let name):
            VStack(spacing: 16) {
                PixelLoadingBlock(width: 10, height: 18)
                Text(DeviceApprovalCopy.approving)
                    .font(.headline)
                    .foregroundStyle(colors.text)
                Text(name)
                    .font(.callout)
                    .foregroundStyle(colors.textMuted)
            }
            .frame(maxWidth: .infinity)
        case .results(let results, let note):
            resultsView(results, note: note)
        }
    }

    private func device(_ code: ApprovalCode) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            LabeledContent(DeviceApprovalCopy.nameLabel, value: code.name)
            LabeledContent(DeviceApprovalCopy.platformLabel, value: DeviceApprovalCopy.platformName(code.platform))
        }
        .font(.callout)
        .foregroundStyle(colors.text)
        .frame(maxWidth: .infinity, alignment: .leading)
        .pixelCodePlate()
    }

    private func browserWarning(_ code: ApprovalCode) -> some View {
        VStack(spacing: 16) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 36))
                .foregroundStyle(colors.warning)
            Text(DeviceApprovalCopy.browserWarningTitle)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            device(code)
            Text(DeviceApprovalCopy.browserWarning)
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(colors.text)
            HStack(spacing: 12) {
                Button(SecureChannelCopy.cancel, role: .cancel, action: onClose)
                    .buttonStyle(.pixel)
                Button(DeviceApprovalCopy.continueAction) { model.continueAfterWarning() }
                    .buttonStyle(.pixelPrimary)
                    .accessibilityIdentifier("device_approval_continue")
            }
            .padding(.top, 4)
        }
    }

    private func confirm(_ code: ApprovalCode) -> some View {
        VStack(spacing: 16) {
            Image(systemName: code.platform == "web" ? "globe" : "iphone")
                .font(.system(size: 40))
                .foregroundStyle(colors.accent)
            Text(DeviceApprovalCopy.confirmTitle)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            device(code)
            Text(DeviceApprovalCopy.confirmDetail)
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(colors.textMuted)
            HStack(spacing: 12) {
                Button(SecureChannelCopy.cancel, role: .cancel, action: onClose)
                    .buttonStyle(.pixel)
                Button(DeviceApprovalCopy.approve) { model.approve() }
                    .buttonStyle(.pixelPrimary)
                    .accessibilityIdentifier("device_approval_approve")
            }
            .padding(.top, 4)
        }
    }

    private func resultsView(_ results: [SecureDeviceApproval.ComputerResult], note: String?) -> some View {
        // The keys of a computer travel only for an approved, a carried or a waiting row.
        let taken = results.contains { [.approved, .carried, .waiting].contains($0.outcome) }
        // A ticket that did not reach the new device: the note tells what to do next.
        let ticketLost = results.contains { $0.outcome == .refused(.ticketNotDelivered) }
        let delivered = taken && note == nil
        let title = !taken
            ? DeviceApprovalCopy.notApprovedTitle
            : (note == nil ? DeviceApprovalCopy.resultsTitle : DeviceApprovalCopy.notFinishedTitle)
        return VStack(spacing: 16) {
            Image(systemName: delivered ? "checkmark.square.fill" : "exclamationmark.triangle.fill")
                .font(.system(size: 40))
                .foregroundStyle(delivered ? colors.ok : colors.warning)
            Text(title)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            if let note, taken || ticketLost {
                Text(note)
                    .font(.callout)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(colors.danger)
            }
            VStack(alignment: .leading, spacing: 10) {
                ForEach(results) { result in
                    resultRow(result)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Button(DeviceApprovalCopy.done, action: onClose)
                .buttonStyle(.pixelPrimary)
        }
    }

    private func resultRow(_ result: SecureDeviceApproval.ComputerResult) -> some View {
        let (icon, tone, text): (String, Color, String) = switch result.outcome {
        case .approved: ("checkmark.square.fill", colors.ok, DeviceApprovalCopy.approved)
        case .carried: ("checkmark.square.fill", colors.ok, DeviceApprovalCopy.carried)
        case .waiting: ("clock", colors.warning, DeviceApprovalCopy.waiting)
        case .refused(let refusal): ("xmark.square.fill", colors.danger, DeviceApprovalCopy.refused(refusal))
        case .notIncluded: ("minus.square", colors.textMuted, DeviceApprovalCopy.notIncluded)
        }
        return HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: icon)
                .foregroundStyle(tone)
            VStack(alignment: .leading, spacing: 2) {
                Text(result.name)
                    .font(.callout.weight(.semibold))
                    .foregroundStyle(colors.text)
                Text(text)
                    .font(.footnote)
                    .foregroundStyle(colors.textMuted)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private func failure(_ message: String, canScanAgain: Bool) -> some View {
        VStack(spacing: 16) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 40))
                .foregroundStyle(colors.warning)
            Text(DeviceApprovalCopy.title)
                .font(MobaideTypography.dialogTitle)
                .foregroundStyle(colors.accent)
            Text(message)
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(colors.textMuted)
            HStack(spacing: 12) {
                Button(DeviceApprovalCopy.close, role: .cancel, action: onClose)
                    .buttonStyle(.pixel)
                if canScanAgain {
                    Button(DeviceApprovalCopy.scanAgain) { model.scanAgain() }
                        .buttonStyle(.pixelPrimary)
                }
            }
            .padding(.top, 4)
        }
    }
}
