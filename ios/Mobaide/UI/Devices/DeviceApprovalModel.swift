import Foundation
import Observation

/// The approving side of a device approval: read the code, show who asks,
/// warn first for a browser, approve, then the result for each computer.
@MainActor
@Observable
final class DeviceApprovalModel {
    enum Step: Equatable {
        case scanning
        /// The code was refused before anything was sent.
        case refused(String)
        case browserWarning(ApprovalCode)
        case confirm(ApprovalCode)
        case approving(name: String)
        case results([SecureDeviceApproval.ComputerResult], note: String?)
        case failed(String)
    }

    private(set) var step: Step = .scanning

    @ObservationIgnored private let approval: SecureDeviceApproval
    @ObservationIgnored private var task: Task<Void, Never>?

    init(approval: SecureDeviceApproval) {
        self.approval = approval
    }

    isolated deinit {
        task?.cancel()
    }

    /// Nothing may close the flow while the orders go out.
    var isBusy: Bool {
        if case .approving = step { return true }
        return false
    }

    /// A scanned or pasted text.
    func onCode(_ text: String) {
        switch approval.check(text) {
        case .valid(let code):
            step = code.platform == "web" ? .browserWarning(code) : .confirm(code)
        case .invalid:
            let isApprovalCode = text.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix(DeviceLink.codeTag + "|")
            step = .refused(isApprovalCode ? DeviceApprovalCopy.invalidCode : DeviceApprovalCopy.notApprovalCode)
        case .expired:
            step = .refused(DeviceApprovalCopy.expired)
        case .ownKey:
            step = .refused(DeviceApprovalCopy.ownKey)
        case .keysUnreadable:
            step = .refused(SecureChannelCopy.keysUnreadable)
        case .signedOut:
            step = .refused(SecureEnrolment.Failure.signedOut.message)
        }
    }

    func continueAfterWarning() {
        guard case .browserWarning(let code) = step else { return }
        step = .confirm(code)
    }

    func approve() {
        guard case .confirm(let code) = step else { return }
        step = .approving(name: code.name)
        task = Task { [weak self, approval] in
            let outcome = await approval.approve(code)
            guard let self, case .approving = self.step else { return }
            switch outcome {
            case .done(let results):
                self.step = .results(results, note: nil)
            case .notDelivered(let results, let message):
                self.step = .results(results, note: message)
            case .noEncryptedComputer:
                self.step = .failed(DeviceApprovalCopy.noComputers)
            case .failed(let message):
                self.step = .failed(message)
            }
        }
    }

    func scanAgain() {
        guard !isBusy else { return }
        step = .scanning
    }
}
