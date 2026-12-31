#if DEBUG
import Foundation
import os

/// Debug builds only: enrols this device with the code that
/// `tests/e2e/manual_stack.py` passes at launch
/// (`-MobaideDevEnrolCode <code>`), with no sheet, as soon as the app is signed
/// in. The code comes from the developer's own shell, so a saved key of an
/// earlier stack is replaced without a question. To take a code as a scan, with
/// the sheet, use `-MobaideDevPairingCode`.
@MainActor
struct DevEnrolment {
    static let codeKey = "MobaideDevEnrolCode"
    private static let attempts = 5
    private static let logger = Logger(subsystem: "com.mobaide.app", category: "DevEnrolment")

    let enrolment: SecureEnrolment
    let keyring: SecureChannelKeyring
    let status: SecureChannelStatus
    let prompt: EnrolmentPrompt
    let agentRepository: AgentRepository
    let authStates: () -> AsyncStream<AuthState>

    func run(defaults: UserDefaults = .standard) async {
        guard let raw = defaults.string(forKey: Self.codeKey), !raw.isEmpty else { return }
        guard case .version2(let code) = PairingPayload.parse(raw), code.isEnrolmentCode else {
            Self.logger.warning("the launch code is not an enrolment code")
            return
        }
        for await state in authStates() where Self.isSignedIn(state) {
            break
        }
        // The prompt "Encrypt this device" must not open while this runs. For
        // each sign-in: the app can start with a session that a new stack
        // refuses, and then sign in to another account.
        let quietPrompt = Task {
            for await state in authStates() where Self.isSignedIn(state) {
                guard let userId = keyring.userId else { continue }
                try? keyring.addEnrolmentAsked([code.agentId], userId: userId)
                prompt.update(agents: agentRepository.currentAgents)
            }
        }
        defer { quietPrompt.cancel() }
        for attempt in 0..<Self.attempts {
            if attempt > 0 {
                try? await Task.sleep(for: .seconds(2))
            }
            let outcome = await enrolment.enrol(
                agentId: code.agentId,
                agentKey: code.agentKeyBytes,
                pairingSecret: code.pairingSecret,
                replacingPin: true
            )
            if outcome == .enrolled {
                status.pinChanged(agentId: code.agentId)
                Self.logger.info("enrolled with the manual stack's computer")
                return
            }
            Self.logger.warning("enrolment failed: \(String(describing: outcome), privacy: .public)")
        }
    }

    private static func isSignedIn(_ state: AuthState) -> Bool {
        state == .userOnly || state == .fullyConnected
    }
}
#endif
