import Foundation
import Observation

/// The prompt of a device with no key for some computers of the account
/// (PROTOCOL.md, "Secure channel client rules"). It names each candidate once
/// per account. A store that cannot be read or written shows no prompt, so a
/// failed write never prompts in a loop.
@MainActor
@Observable
final class EnrolmentPrompt {
    struct Candidate: Equatable, Sendable, Identifiable {
        let agentId: String
        let name: String
        var id: String { agentId }
    }

    /// The home screen that shows the prompt.
    enum Host: Equatable, Sendable {
        case agents
        case sessions
    }

    struct Shown: Equatable {
        let host: Host
        let candidates: [Candidate]
    }

    enum Flow: Equatable, Sendable {
        case approveFromPhone
        /// The "Secure this computer" steps of one computer, or with nil the
        /// scanner and its paste box: an enrolment code names its computer.
        case code(agentId: String?)
    }

    /// A new value for each choice, so the same flow can be asked for twice.
    struct FlowRequest: Equatable {
        let number: Int
        let flow: Flow
    }

    private struct Account: Equatable {
        let userId: String
        var asked: Set<String>
        var hasDeviceKey: Bool
    }

    /// The open prompt. New candidates do not change who it names.
    private(set) var shown: Shown?
    /// Set when a choice opens a flow; the root agents list runs it.
    private(set) var flowRequest: FlowRequest?
    private var agents: [AgentSummaryResponse] = []
    private var account: Account?

    @ObservationIgnored private var writeFailedFor: String?
    @ObservationIgnored private let keyring: SecureChannelKeyring
    @ObservationIgnored private let status: SecureChannelStatus

    init(keyring: SecureChannelKeyring, status: SecureChannelStatus) {
        self.keyring = keyring
        self.status = status
    }

    /// Each new agent list. The asked names and the device key of the signed-in
    /// account are read again, so a new sign-in starts from its own store.
    func update(agents: [AgentSummaryResponse]) {
        self.agents = agents
        let next = readAccount()
        if account != next {
            account = next
        }
    }

    private func readAccount() -> Account? {
        guard let userId = keyring.userId, writeFailedFor != userId else { return nil }
        do {
            return Account(
                userId: userId,
                asked: try keyring.enrolmentAskedAgents(userId: userId),
                hasDeviceKey: try keyring.existingDeviceKey(userId: userId) != nil
            )
        } catch {
            return nil
        }
    }

    var candidates: [Candidate] {
        guard let account, account.hasDeviceKey, !status.keysUnreadable, status.loadedUserId == account.userId else {
            return []
        }
        var seen: Set<String> = []
        return agents.compactMap { agent in
            let agentId = agent.agent_id
            guard seen.insert(agentId).inserted,
                  status.approvalTickets[agentId] == nil,
                  status.approvalMarks[agentId] == nil,
                  !account.asked.contains(agentId),
                  // A computer that never told its version cannot take a
                  // device yet: it is named when it does.
                  agent.canUseSecureChannel,
                  status.state(of: agent) == .notEnrolled
            else { return nil }
            return Candidate(agentId: agentId, name: agent.name)
        }
    }

    /// The computers of the open prompt. One that is no candidate any more, for
    /// example removed from the account, leaves the prompt.
    var shownCandidates: [Candidate] {
        guard let shown else { return [] }
        let current = Set(candidates.map(\.agentId))
        return shown.candidates.filter { current.contains($0.agentId) }
    }

    /// A home screen is on top and shows nothing of its own: the prompt opens
    /// there when it has candidates and no prompt is open.
    func open(on host: Host) {
        guard shown == nil else { return }
        let found = candidates
        guard !found.isEmpty else { return }
        shown = Shown(host: host, candidates: found)
    }

    /// Each choice, "Not now" included, names the shown computers as asked.
    /// Safe to call more than once.
    func close(choosing flow: Flow? = nil) {
        if let shown {
            self.shown = nil
            markAsked(Set(shown.candidates.map(\.agentId)))
        }
        if let flow {
            flowRequest = FlowRequest(number: (flowRequest?.number ?? 0) + 1, flow: flow)
        }
    }

    /// The host stopped showing the prompt with no choice made, for example
    /// under a session that a notification opened. Nothing is marked as asked,
    /// so the prompt opens again on the next ready home screen.
    func withdraw(from host: Host) {
        if shown?.host == host {
            shown = nil
        }
    }

    private func markAsked(_ agentIds: Set<String>) {
        // After a sign-out the store of that account is gone: nothing is written.
        guard var account, keyring.userId == account.userId else { return }
        account.asked.formUnion(agentIds)
        do {
            try keyring.addEnrolmentAsked(agentIds, userId: account.userId)
            self.account = account
        } catch {
            writeFailedFor = account.userId
            self.account = nil
        }
    }
}
