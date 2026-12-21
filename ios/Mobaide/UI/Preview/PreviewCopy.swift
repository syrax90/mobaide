import Foundation

/// Web `previewText.ts` and Android `PreviewCopy` hold the same text.
enum PreviewCopy {
    static let menu = "Preview…"
    static let title = "Preview"
    static let detected = "Detected in this session"
    static let noCandidates = "No dev server found in this session yet."
    static let openPreviews = "Open previews"
    static let noGrants = "No previews are open."
    static let anotherPort = "Another port…"
    static let portLabel = "Port"
    static let open = "Open"
    static let stop = "Stop"
    static let close = "Close"
    static let note =
        "Preview pages pass the Mobaide relay without end-to-end encryption. Only your account can open them."
    static let outdated = "Update Mobaide on the computer to use previews."
    static let strict = "Previews are off while this computer is in strict mode."
    static let off = "Previews are turned off for this computer."
    static let offAction = "Agent settings"
    static let relayUnsupported = "This server does not offer previews."
    static let checking = "Checking previews…"
    static let unreachable = "Couldn’t reach the computer. Is it online?"
    static let retry = "Try again"
    static let portOutOfRange = "Enter a port from 1024 to 65535."
    static let opening = "Opening…"
    static let linkTitle = "Open this link?"
    static let openPreview = "Open preview"
    static let openLink = "Open link"
    static let allowLabel = "Allow previews"
    static let settingTitle = "Previews"
    static let secureFirstTitle = "Secure this device first"
    static let secureFirst =
        "This computer already has a device with end-to-end encryption, so it opens previews only from "
        + "encrypted devices. This device is not encrypted yet. Secure it once, then open the preview again."
    static let secureFirstSetting =
        "This computer already has a device with end-to-end encryption, so only encrypted devices can "
        + "change this setting. Choose “Secure this computer” on this screen, then try again."

    static func linkHint(_ port: Int) -> String {
        "It points at port \(port) on the computer. Open preview shows that page through Mobaide; "
            + "Open link opens it on this device."
    }

    static func allowHint(_ agent: String) -> String {
        "Lets you open a dev server that runs on \(agent) in a browser tab. Each preview still needs "
            + "your tap for its port. Turning this off closes every preview."
    }

    static func allowSaveFailed(_ agent: String) -> String { "Couldn’t save this setting on \(agent). Try again." }

    /// The `code` of a `{"detail": {"code", "message"}}` refusal, or a bare code as the detail.
    static func errorCode(_ error: Error) -> String? {
        guard let body = (error as? APIError)?.errorBody else { return nil }
        if let detail = SessionGitDetail.parse(body) { return detail.code }
        guard let detail = ConflictDetail.stringOrNil(from: body),
              detail.range(of: "^[a-z_]+$", options: .regularExpression) != nil
        else { return nil }
        return detail
    }

    /// The computer has enrolled devices, and this one is not encrypted: the user must secure it first.
    static func isSecureFirst(_ error: Error) -> Bool { errorCode(error) == "secure_channel_required" }

    /// One short text for each refusal of the agent and the relay; the server's own message otherwise.
    static func errorText(_ error: Error, port: Int?) -> String {
        switch errorCode(error) {
        case "no_listener": return port.map { "Nothing listens on port \($0)." } ?? "Nothing listens on that port."
        case "port_is_agent": return "That port belongs to the Mobaide agent itself."
        case "port_out_of_range": return portOutOfRange
        case "too_many_grants": return "8 previews are open on this computer. Stop one first."
        case "secure_channel_required": return secureFirst
        case "grant_not_found": return "That preview closed. Open it again."
        case "agent_offline": return "The computer is offline."
        case "preview_disabled": return "Previews are off on this server."
        case "rate_limited": return "Too many previews opened in the last minute. Try again shortly."
        case "budget_exceeded": return "Today’s preview data is used up. Try again tomorrow."
        case "strict_mode": return strict
        case "previews_off": return off
        case "relay_unsupported": return relayUnsupported
        default:
            if let body = (error as? APIError)?.errorBody {
                if let message = SessionGitDetail.parse(body)?.message { return message }
                if let detail = ConflictDetail.stringOrNil(from: body), !detail.isEmpty { return detail }
            }
            return "Couldn’t open the preview. Try again."
        }
    }
}
