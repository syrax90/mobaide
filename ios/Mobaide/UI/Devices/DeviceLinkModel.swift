import Foundation
import Observation

/// The new device's side of a device approval: the approval code as a QR
/// and as text, a wait for the sealed agent keys, then the pins and the
/// approval tickets.
@MainActor
@Observable
final class DeviceLinkModel {
    struct Result: Equatable {
        let approvedBy: String
        /// The computers whose key this device has now: newly pinned, or pinned already.
        let usable: Int
        let shared: Int
        /// The computers whose add order waits in the approving device's queue.
        let waiting: [String]
        let notSaved: [String]
        /// The computers of `usable` for which this device holds an approval
        /// ticket: it connects when such a computer is online.
        let carried: Int

        /// The computers that took the approval already. One that waits for
        /// this device's ticket (`carried`) is not among them: it must be
        /// online first, and it can still refuse the ticket.
        var usableNow: Int { usable - waiting.count - carried }
    }

    enum Step: Equatable {
        case starting
        /// The code text holds the link secret: it stays in memory and leaves
        /// the device only through the QR and the explicit Copy action.
        case showing(text: String, expiresAt: Date)
        case expired
        case applying
        case confirmReplacement(computer: String, savedFingerprint: String, newFingerprint: String)
        case done(Result)
        case failed(String)
    }

    private(set) var step: Step = .starting

    @ObservationIgnored private let linking: SecureDeviceLinking
    @ObservationIgnored private let secureChannelStatus: SecureChannelStatus
    @ObservationIgnored private let agentName: @MainActor (String) -> String?
    @ObservationIgnored private let refreshAgents: @MainActor () async -> Void
    @ObservationIgnored private let sleeper: any Sleeper
    @ObservationIgnored private let now: @Sendable () -> Date
    @ObservationIgnored private var link: SecureDeviceLinking.Link?
    @ObservationIgnored private var task: Task<Void, Never>?
    @ObservationIgnored private var answer: CheckedContinuation<Bool, Never>?

    init(
        linking: SecureDeviceLinking,
        secureChannelStatus: SecureChannelStatus,
        agentName: @escaping @MainActor (String) -> String?,
        refreshAgents: @escaping @MainActor () async -> Void,
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.linking = linking
        self.secureChannelStatus = secureChannelStatus
        self.agentName = agentName
        self.refreshAgents = refreshAgents
        self.sleeper = sleeper
        self.now = now
    }

    isolated deinit {
        task?.cancel()
        answer?.resume(returning: false)
    }

    /// Nothing may close the flow while the keys are checked and pinned.
    var isBusy: Bool {
        switch step {
        case .applying, .confirmReplacement: true
        default: false
        }
    }

    /// Starts a link and shows its code, then asks for it every 2 seconds.
    func start() {
        task?.cancel()
        step = .starting
        task = Task { [weak self, linking] in
            let started = await linking.start()
            guard let self, !Task.isCancelled else {
                if case .success(let link) = started { await linking.delete(linkId: link.code.linkId) }
                return
            }
            switch started {
            case .success(let link):
                self.link = link
                self.step = .showing(text: link.text, expiresAt: link.expiresAt)
                await self.waitForApproval(link)
            case .failure(let failure):
                self.step = .failed(Self.message(for: failure))
            }
        }
    }

    /// The Cancel action and the sheet's dismissal: the link goes at once.
    func cancel() {
        task?.cancel()
        task = nil
        answer?.resume(returning: false)
        answer = nil
        if let link {
            self.link = nil
            Task { [linking] in await linking.delete(linkId: link.code.linkId) }
        }
    }

    func newCode() {
        cancel()
        start()
    }

    /// The answer to the replace-key question of one computer.
    func answerReplacement(_ replace: Bool) {
        answer?.resume(returning: replace)
        answer = nil
    }

    private func waitForApproval(_ link: SecureDeviceLinking.Link) async {
        // The relay ends the link at its expiry; a little more covers a slow
        // clock or an answer that did not come.
        let giveUp = link.expiresAt.addingTimeInterval(30)
        while !Task.isCancelled {
            guard (try? await sleeper.sleep(for: SecureDeviceLinking.pollInterval)) != nil, !Task.isCancelled else { return }
            switch await linking.poll(link) {
            case .waiting, .unanswered:
                if now() > giveUp {
                    expire(link)
                    return
                }
            case .expired:
                expire(link)
                return
            case .ready(let sealed):
                guard !Task.isCancelled else { return }
                await apply(sealed, link: link)
                return
            }
        }
    }

    private func expire(_ link: SecureDeviceLinking.Link) {
        guard !Task.isCancelled else { return }
        self.link = nil
        step = .expired
        Task { [linking] in await linking.delete(linkId: link.code.linkId) }
    }

    private func apply(_ sealed: String, link: SecureDeviceLinking.Link) async {
        step = .applying
        defer { self.link = nil }
        guard let linked = linking.open(sealed, link: link) else {
            await linking.delete(linkId: link.code.linkId)
            step = .failed(DeviceLinkCopy.cannotCheck)
            return
        }
        await refreshAgents()
        var usable = 0
        var waiting: [String] = []
        var notSaved: [String] = []
        var carried = 0
        for agent in linked.agents {
            let name = agentName(agent.agentId) ?? agent.agentId
            let approvedBy = linked.approvedByName
            var outcome = await linking.pin(agent, approvedBy: approvedBy, link: link, replacing: false)
            if case .confirmReplacement(let saved, let new) = outcome {
                step = .confirmReplacement(computer: name, savedFingerprint: saved, newFingerprint: new)
                let replace = await withCheckedContinuation { self.answer = $0 }
                // Closed while the question was open: pin nothing more.
                guard !Task.isCancelled else { return }
                step = .applying
                outcome = replace
                    ? await linking.pin(agent, approvedBy: approvedBy, link: link, replacing: true)
                    : .failed
            }
            switch outcome {
            case .pinned, .unchanged:
                usable += 1
                if agent.order == .queued {
                    waiting.append(name)
                }
                if agent.order == .ticket {
                    carried += 1
                }
                secureChannelStatus.pinChanged(agentId: agent.agentId)
            case .failed, .confirmReplacement:
                notSaved.append(name)
            }
        }
        await linking.delete(linkId: link.code.linkId)
        secureChannelStatus.refresh()
        if carried > 0 {
            await linking.presentTickets()
        }
        step = .done(Result(
            approvedBy: linked.approvedByName,
            usable: usable,
            shared: linked.agents.count,
            waiting: waiting,
            notSaved: notSaved,
            carried: carried
        ))
    }

    private static func message(for failure: SecureDeviceLinking.StartFailure) -> String {
        switch failure {
        case .signedOut: SecureEnrolment.Failure.signedOut.message
        case .keysUnreadable: SecureChannelCopy.keysUnreadable
        case .noDeviceKey: DeviceLinkCopy.noDeviceKey
        case .tooManyLinks: DeviceLinkCopy.tooManyLinks
        case .failed(let reason): reason
        }
    }
}
