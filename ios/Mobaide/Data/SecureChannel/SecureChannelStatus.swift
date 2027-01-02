import Foundation
import Observation

/// What the app shows for one computer. Android and web show the same texts.
enum SecureChannelState: Equatable, Sendable {
    case encrypted(fingerprint: String)
    /// No account on this device has a pinned key for this computer: the user
    /// gets the approval of an enrolled phone, or enrols at the computer.
    case notEnrolled
    /// Like `notEnrolled`, but the computer runs a Mobaide from before the
    /// secure channel: this app cannot use it.
    case updateComputer
    /// The open result said `device_not_enrolled`. The pin stays.
    case deviceRemoved(fingerprint: String)
    /// The handshake failed three times in a row while the computer was online.
    case keyChanged(fingerprint: String)
    /// The open result said `browsers_refused`. The pin stays.
    case browsersRefused(fingerprint: String)
    /// The open result said `device_not_enrolled`, and another device of the
    /// account approved this one: its add order has not reached the computer.
    case approvalPending(fingerprint: String, approvedBy: String)
    /// This device holds an approval ticket for the computer, and the computer
    /// has not taken it yet. `online` is what the agent list shows.
    case approvalCarried(fingerprint: String, approvedBy: String, online: Bool)
    /// The open result said `device_not_enrolled` while this device holds an
    /// approval ticket: the computer runs a Mobaide that reads no tickets.
    case approvalUnread(fingerprint: String, approvedBy: String)
    /// The open result said `approval_refused`. The ticket is gone, the pin stays.
    case approvalRefused(fingerprint: String, reason: ApprovalTicket.Refusal)
    /// Another account on this device has a pinned key for this computer. The
    /// signed-in account has none.
    case securedByOtherAccount
    case keysUnreadable

    /// The device opens no usable connection to this computer in this state.
    var isBlocking: Bool {
        if case .encrypted = self { return false }
        return true
    }

    /// An open session shows the full notice, with the ways in, in place of the
    /// chip. An approval on its way connects by itself, so its line on the chip
    /// is enough.
    var hasSessionNotice: Bool {
        if case .approvalCarried = self { return false }
        return isBlocking
    }

    /// The user can fix this state with a code from `mobaide-agent devices add`.
    var offersEnrolment: Bool {
        switch self {
        case .notEnrolled, .deviceRemoved, .keyChanged, .securedByOtherAccount, .approvalPending, .approvalUnread,
             .approvalRefused:
            true
        case .encrypted, .updateComputer, .keysUnreadable, .browsersRefused, .approvalCarried: false
        }
    }

    var fingerprint: String? {
        switch self {
        case .encrypted(let fingerprint), .deviceRemoved(let fingerprint), .keyChanged(let fingerprint),
             .browsersRefused(let fingerprint), .approvalPending(let fingerprint, _),
             .approvalCarried(let fingerprint, _, _), .approvalUnread(let fingerprint, _),
             .approvalRefused(let fingerprint, _):
            fingerprint
        case .notEnrolled, .updateComputer, .securedByOtherAccount, .keysUnreadable:
            nil
        }
    }
}

enum SecureChannelCopy {
    static let encrypted = "Encrypted"
    static let encryptedDetail = "Session traffic between this device and this computer is encrypted."
    static let notEnrolled = "This computer accepts only encrypted devices."
    static let approvalHint = "Approve this device from a phone that this computer already accepts."
    /// Both ways in, the approval first.
    static let notEnrolledDetail = approvalHint
        + " Or run mobaide-agent devices add on the computer (on Windows, as administrator) and scan the code."
    static let secureAction = "Secure this computer"
    static let stepRun = "1. On the computer, run: mobaide-agent devices add\n"
        + "On Windows, run it in a terminal that you opened as administrator."
    static let stepScan = "2. Scan the code that it shows."
    static let updateComputer = "Update Mobaide on this computer. Its version is too old for this app."
    static let deviceRemoved = "This device was removed from this computer."
    static let keyChanged = "This computer's key changed."
    static let keyChangedDetail = "Pair again at the computer: run mobaide-agent devices add "
        + "(on Windows, as administrator) and scan the code."
    static let securedByOtherAccount = "This computer is secured by another account on this device."
    static let keysUnreadable = "Cannot read the encryption keys on this device."
    static let savedKeyLabel = "Saved key:"
    static let newKeyLabel = "New key:"
    static let tryAgain = "Try again"
    static let scanCode = "Scan code"
    static let fingerprintLabel = "Key fingerprint"
    static let fingerprintHint = "To check it, run mobaide-agent key on the computer. The text must match."
    static let replaceTitle = "This computer has a new key. Replace the saved key?"
    static let replaceDetail = "Only continue if you ran the command on your own computer."
    static let replaceConfirm = "Replace key"
    static let cancel = "Cancel"
    static let browsersRefused = "This computer does not accept browsers."
    static let browsersRefusedDetail = "To allow them, turn on Allow browsers in this computer's device list "
        + "on an enrolled phone, or run on the computer: mobaide-agent devices browsers allow"
    static let approvalPending = "Waiting for the approval to reach this computer."
    static let approveFromDevice = "Approve from another device"
    static let codeTitle = "Or use a code from the computer"

    static let approvalUnread = "Update Mobaide on this computer."
    static let approvalRefusedDetail = "Approve this device again from a phone that this computer already accepts, "
        + "or run mobaide-agent devices add on the computer "
        + "(on Windows, as administrator) and scan the code."

    static func approvalCarried(_ approvedBy: String, online: Bool) -> String {
        online
            ? "Approved by \(approvedBy). Connecting…"
            : "Approved by \(approvedBy). Waiting for this computer to come online."
    }

    static func approvalUnreadDetail(_ approvedBy: String) -> String {
        "\(approvedBy) approved this device, but this computer runs a Mobaide that cannot read the approval. "
            + "After the update, this device connects by itself. "
            + "Or run mobaide-agent devices add on the computer (on Windows, as administrator) and scan the code."
    }

    static func approvalRefused(_ reason: ApprovalTicket.Refusal) -> String {
        switch reason {
        case .approverNotEnrolled: "The device that approved this one is no longer on this computer's list."
        case .approverIsBrowser: "A browser cannot approve a device."
        case .orderOutOfDate: "The approval is too old."
        case .deviceRemovedLater: "This device was removed from this computer after the approval."
        case .ticketInvalid: "This computer did not accept the approval."
        }
    }

    static func approvalPendingDetail(_ approvedBy: String) -> String {
        "It arrives when \(approvedBy) next connects to this computer while the computer is online. "
            + "Or run mobaide-agent devices add on the computer (on Windows, as administrator) and scan the code."
    }

    static let logoutTitle = "Log out?"

    static let minProtocolVersion = 8

    /// The title when an enrolment did not end with access.
    static let noAccessTitle = "This device still has no access"
    static let pairedSecureNext = "The computer is in your account. To use it on this device, secure this computer."

    static func pairedNotEnrolled(_ reason: String) -> String {
        "The computer is paired, but this device has no access to it yet. \(reason)"
    }

    static func line(_ state: SecureChannelState) -> String {
        switch state {
        case .encrypted: encrypted
        case .notEnrolled: notEnrolled
        case .updateComputer: updateComputer
        case .deviceRemoved: deviceRemoved
        case .keyChanged: keyChanged
        case .securedByOtherAccount: securedByOtherAccount
        case .keysUnreadable: keysUnreadable
        case .browsersRefused: browsersRefused
        case .approvalPending: approvalPending
        case .approvalCarried(_, let approvedBy, let online): approvalCarried(approvedBy, online: online)
        case .approvalUnread: approvalUnread
        case .approvalRefused(_, let reason): approvalRefused(reason)
        }
    }

    /// The text under the one-line state, when the state has one.
    static func detail(_ state: SecureChannelState) -> String? {
        switch state {
        case .encrypted: encryptedDetail
        case .keyChanged: keyChangedDetail
        case .notEnrolled: notEnrolledDetail
        case .deviceRemoved, .securedByOtherAccount: stepRun + "\n" + stepScan
        case .browsersRefused: browsersRefusedDetail
        case .approvalPending(_, let approvedBy): approvalPendingDetail(approvedBy)
        case .approvalUnread(_, let approvedBy): approvalUnreadDetail(approvedBy)
        case .approvalRefused: approvalRefusedDetail
        case .updateComputer, .keysUnreadable, .approvalCarried: nil
        }
    }
}

extension AgentSummaryResponse {
    /// The relay's hint says that this computer can use the secure channel.
    var canUseSecureChannel: Bool {
        (agent_protocol_version ?? 0) >= SecureChannelCopy.minProtocolVersion
    }
}

/// Carries the reports of the secure connections, in order, to the status.
final class SecureChannelReporter: SecureChannelReporting, Sendable {
    let reports: AsyncStream<SecureChannelReport>
    private let sink: AsyncStream<SecureChannelReport>.Continuation

    init() {
        (reports, sink) = AsyncStream.makeStream(of: SecureChannelReport.self)
    }

    func report(_ report: SecureChannelReport) {
        sink.yield(report)
    }
}

/// The secure channel state of each computer of the signed-in account.
///
/// The pins and the approval tickets come from the key store. "Removed", "key changed" and
/// "approval refused" come only from the secure connections: an open result, or failed handshakes.
/// None changes a key. The refusal reason is stored for the account, so it holds after a restart,
/// when the computer says only `device_not_enrolled`.
@MainActor
@Observable
final class SecureChannelStatus {
    static let handshakeFailuresForKeyChanged = 3

    private enum Issue: Equatable {
        case deviceRemoved
        case keyChanged
        case browsersRefused
        case approvalRefused(ApprovalTicket.Refusal)
    }

    private(set) var keysUnreadable = false
    /// Agent ID to the fingerprint of its pinned key.
    private(set) var fingerprints: [String: String] = [:]
    /// The agents that only another account on this device has pinned.
    private(set) var pinnedByOtherAccounts: Set<String> = []
    /// Agent ID to the name of the device whose approval is on the way to it.
    private(set) var approvalMarks: [String: String] = [:]
    /// Agent ID to the name of the device whose approval ticket this device
    /// holds for it.
    private(set) var approvalTickets: [String: String] = [:]
    /// The account whose keys the last read of the key store returned. nil
    /// before the first read, and while the keys cannot be read.
    private(set) var loadedUserId: String?
    private var issues: [String: Issue] = [:]
    /// Counts each time a computer takes this device after a block. What a
    /// screen asked for in the meantime was refused, so it loads again on a
    /// new value.
    private(set) var accessEpoch = 0
    /// Set while a flow that gives this device access is open over the screen
    /// that asked for it (`SecureAccessHost`).
    private(set) var accessRequest: AccessRequest?
    /// A full-screen cover runs these flows itself: no screen below it can open
    /// a sheet over it.
    var coverHostsAccess = false

    enum AccessRequest: Equatable {
        /// "Approve from another device": this device's approval code.
        case approval
        /// "Secure this computer": the steps, then the scanner.
        case secure(agentId: String)
    }

    @ObservationIgnored private var handshakeFailures: [String: Int] = [:]
    @ObservationIgnored private let keyring: SecureChannelKeyring
    @ObservationIgnored private let orderQueue: SecureOrderQueue?
    @ObservationIgnored private let isAgentOnline: @MainActor (String) -> Bool
    @ObservationIgnored private var tasks: [Task<Void, Never>] = []
    /// Runs with each rise of `accessEpoch`, for the connections that wait to
    /// try again: the agent that takes this device, or nil when the keys can be
    /// read again, which counts for every agent.
    @ObservationIgnored var onAccess: @MainActor (_ agentId: String?) -> Void = { _ in }

    init(
        keyring: SecureChannelKeyring,
        orderQueue: SecureOrderQueue? = nil,
        isAgentOnline: @escaping @MainActor (String) -> Bool
    ) {
        self.keyring = keyring
        self.orderQueue = orderQueue
        self.isAgentOnline = isAgentOnline
    }

    /// Idempotent. Reads the pins now and after each change of the auth state.
    func start(reports: AsyncStream<SecureChannelReport>, authStates: AsyncStream<AuthState>) {
        guard tasks.isEmpty else { return }
        tasks.append(Task { [weak self] in
            for await report in reports {
                self?.apply(report)
            }
        })
        tasks.append(Task { [weak self] in
            for await state in authStates {
                if state == .unauthenticated {
                    self?.forgetAccount()
                }
                self?.refresh()
            }
        })
    }

    func state(agentId: String, protocolVersion: Int?) -> SecureChannelState {
        if keysUnreadable { return .keysUnreadable }
        guard let fingerprint = fingerprints[agentId] else {
            if pinnedByOtherAccounts.contains(agentId) { return .securedByOtherAccount }
            // The relay's hint selects only the text. An unknown version is not "too old".
            if let protocolVersion, protocolVersion < SecureChannelCopy.minProtocolVersion { return .updateComputer }
            return .notEnrolled
        }
        switch issues[agentId] {
        case .deviceRemoved:
            if let approvedBy = approvalTickets[agentId] {
                return .approvalUnread(fingerprint: fingerprint, approvedBy: approvedBy)
            }
            if let approvedBy = approvalMarks[agentId] {
                return .approvalPending(fingerprint: fingerprint, approvedBy: approvedBy)
            }
            return .deviceRemoved(fingerprint: fingerprint)
        case .keyChanged: return .keyChanged(fingerprint: fingerprint)
        case .browsersRefused: return .browsersRefused(fingerprint: fingerprint)
        case .approvalRefused(let reason): return .approvalRefused(fingerprint: fingerprint, reason: reason)
        case nil:
            if let approvedBy = approvalTickets[agentId] {
                return .approvalCarried(fingerprint: fingerprint, approvedBy: approvedBy, online: isAgentOnline(agentId))
            }
            return .encrypted(fingerprint: fingerprint)
        }
    }

    func state(of agent: AgentSummaryResponse) -> SecureChannelState {
        state(agentId: agent.agent_id, protocolVersion: agent.agent_protocol_version)
    }

    /// The key store was read: before that, no pin says nothing.
    var isReady: Bool { keysUnreadable || loadedUserId != nil }

    func isBlocked(_ agentId: String) -> Bool {
        state(agentId: agentId, protocolVersion: nil).isBlocking
    }

    /// Runs `change` and counts it when it gave this device access to the agent.
    private func countingAccess(agentId: String, _ change: () -> Void) {
        let wasBlocked = isBlocked(agentId)
        change()
        if wasBlocked, !isBlocked(agentId) {
            accessEpoch += 1
            onAccess(agentId)
        }
    }

    /// Reads the key store again. Also the "Try again" action.
    func refresh() {
        let wasUnreadable = keysUnreadable
        defer {
            if wasUnreadable, !keysUnreadable {
                accessEpoch += 1
                onAccess(nil)
            }
        }
        do {
            fingerprints = try keyring.pinnedAgentKeys().mapValues(SecureChannelKeyring.fingerprint(of:))
            pinnedByOtherAccounts = try keyring.agentsPinnedByOtherAccounts()
            approvalTickets = try keyring.approvalTickets().mapValues(\.approved_by)
            keysUnreadable = false
            loadedUserId = keyring.userId
            approvalMarks = keyring.userId.flatMap { try? orderQueue?.approvalMarks(userId: $0) } ?? [:]
            restoreApprovalRefusals()
        } catch {
            keysUnreadable = true
            loadedUserId = nil
        }
    }

    /// A pin was written for this agent: what the old connections said is
    /// stale, also a stored reason that this start did not read yet.
    func pinChanged(agentId: String) {
        countingAccess(agentId: agentId) {
            issues[agentId] = nil
            if let userId = keyring.userId {
                try? orderQueue?.clearApprovalRefusal(agentId: agentId, userId: userId)
            }
            handshakeFailures[agentId] = nil
            refresh()
        }
    }

    /// The reasons of refused approvals from before this start. A reason holds
    /// only for an agent that is still pinned and has no newer ticket, and `device_not_enrolled` says
    /// nothing newer than it.
    private func restoreApprovalRefusals() {
        guard let orderQueue, let userId = keyring.userId,
              let stored = try? orderQueue.approvalRefusals(userId: userId)
        else { return }
        for (agentId, reason) in stored {
            guard fingerprints[agentId] != nil, approvalTickets[agentId] == nil else {
                try? orderQueue.clearApprovalRefusal(agentId: agentId, userId: userId)
                continue
            }
            if issues[agentId] == nil || issues[agentId] == .deviceRemoved {
                issues[agentId] = .approvalRefused(ApprovalTicket.Refusal(reason: reason))
            }
        }
    }

    /// Sets or clears what the connections said about one agent. The reason
    /// of a refused approval is stored and deleted with it: the code only,
    /// never the ticket.
    private func setIssue(_ issue: Issue?, agentId: String) {
        let old = issues[agentId]
        guard old != issue else { return }
        issues[agentId] = issue
        guard let userId = keyring.userId else { return }
        if case .approvalRefused(let reason) = issue {
            try? orderQueue?.setApprovalRefusal(agentId: agentId, reason: reason.rawValue, userId: userId)
        } else if case .approvalRefused = old {
            try? orderQueue?.clearApprovalRefusal(agentId: agentId, userId: userId)
        }
    }

    func retry() {
        keyring.forgetCachedKeys()
        refresh()
    }

    func requestAccess(_ request: AccessRequest) {
        accessRequest = request
    }

    func accessFlowEnded() {
        accessRequest = nil
    }

    private func forgetAccount() {
        issues = [:]
        handshakeFailures = [:]
        approvalMarks = [:]
        approvalTickets = [:]
        accessRequest = nil
        loadedUserId = nil
    }

    /// The store is the truth for a ticket: the connection that carried it
    /// deleted it before its report came here.
    private func rereadApprovalTicket(agentId: String) {
        guard approvalTickets[agentId] != nil else { return }
        approvalTickets[agentId] = keyring.heldApprovalTicket(agentId: agentId)?.ticket.approved_by
    }

    private func apply(_ report: SecureChannelReport) {
        switch report {
        case .opened(let agentId), .handshakeCompleted(let agentId):
            countingAccess(agentId: agentId) { take(report) }
        default:
            take(report)
        }
    }

    private func take(_ report: SecureChannelReport) {
        switch report {
        case .handshakeFailed(let agentId):
            guard isAgentOnline(agentId) else { return }
            let failures = (handshakeFailures[agentId] ?? 0) + 1
            handshakeFailures[agentId] = failures
            if failures >= Self.handshakeFailuresForKeyChanged, issues[agentId] == nil {
                issues[agentId] = .keyChanged
            }
        case .handshakeCompleted(let agentId):
            handshakeFailures[agentId] = nil
            if issues[agentId] == .keyChanged {
                issues[agentId] = nil
            }
        case .opened(let agentId):
            // First: a stored reason that was not read yet goes too.
            if keysUnreadable {
                refresh()
            }
            setIssue(nil, agentId: agentId)
            // The approval reached the computer: the mark has done its work.
            if approvalMarks[agentId] != nil {
                approvalMarks[agentId] = nil
                if let userId = keyring.userId {
                    try? orderQueue?.clearApprovalMark(agentId: agentId, userId: userId)
                }
            }
            rereadApprovalTicket(agentId: agentId)
        case .refused(let agentId, let refusal):
            switch refusal {
            case .deviceNotEnrolled:
                // After a refused ticket the device is not on the list. That
                // open result says nothing new, and the reason stays.
                if case .approvalRefused = issues[agentId] { break }
                setIssue(.deviceRemoved, agentId: agentId)
            case .browsersRefused: setIssue(.browsersRefused, agentId: agentId)
            case .pairingRefused, .openRefused, .approvalRefused: break
            }
        case .approvalRefused(let agentId, let reason):
            setIssue(.approvalRefused(reason), agentId: agentId)
            rereadApprovalTicket(agentId: agentId)
        case .keysUnreadable:
            if !keysUnreadable {
                keysUnreadable = true
            }
        case .keysReadable:
            refresh()
        }
    }
}
