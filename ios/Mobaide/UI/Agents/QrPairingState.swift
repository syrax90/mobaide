import Foundation

/// QR-pairing state machine (Android `QrPairingState`). Drives the claim UI
/// from scan → TOFU confirm → claim → ≤60 s wait for the agent tunnel to come
/// online. `error` is a refused or unsent claim; `waitTimedOut` is a claim
/// that succeeded whose agent has not connected back yet.
///
/// A version 2 code adds the secure channel steps: `securing` while the device
/// enrols with the computer, `confirmingKeyReplacement` when a different key is
/// already pinned for it, `secured` after an enrolment code, and `notSecured`
/// when the pairing worked and the enrolment did not. `waysIn` is false when
/// no approval and no code can help, as for a computer that is too old.
enum QrPairingState: Equatable, Sendable {
    case idle
    case confirming(ParsedQrPairingPayload)
    case claiming(ParsedQrPairingPayload)
    case waitingForOnline(agentId: String, friendlyName: String, elapsedSeconds: Int, wsDeliveredAtClaim: Bool?)
    case waitTimedOut(agentId: String, friendlyName: String, wsDeliveredAtClaim: Bool?)
    case securing(friendlyName: String?)
    case confirmingKeyReplacement(
        agentId: String, friendlyName: String, savedFingerprint: String, newFingerprint: String
    )
    case success(agentId: String, friendlyName: String)
    case secured(friendlyName: String)
    case notSecured(friendlyName: String, message: String, waysIn: Bool)
    case error(String)

    /// A non-idle state has an in-flight pairing flow to present.
    var isActive: Bool {
        if case .idle = self { return false }
        return true
    }

    /// A request is in flight whose result must reach the screen: the dialog
    /// must not be dismissable.
    var isClaiming: Bool {
        switch self {
        case .claiming, .securing: true
        default: false
        }
    }
}
