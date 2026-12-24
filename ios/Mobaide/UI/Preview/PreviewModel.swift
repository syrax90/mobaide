import Foundation
import Observation

/// Dev-server previews for one session screen (chat or terminal); mirror of
/// Android `PreviewViewModel`. The grants live in `PreviewRepository`, which
/// `previews.changed` keeps fresh; the port hints of the session have no
/// event, so they are read again every 5 s while the sheet is open, and only then.
@MainActor
@Observable
final class PreviewModel {
    private static let sheetPollSeconds: UInt64 = 5

    enum Content: Equatable {
        case checking
        /// The agent did not answer.
        case unreachable
        /// The agent predates previews (no `capabilities.preview`).
        case outdated
        case strict
        /// "Allow previews" is off on the computer.
        case off
        /// The agent says the relay does not offer previews, or gives a reason this build does not know.
        case relayUnsupported
        case ready(candidates: [PreviewCandidate], grants: [PreviewGrant])
    }

    enum AgentSupport { case checking, unreachable, no, yes }

    /// A tapped chat link that points at a dev server: Open preview or Open link.
    struct PendingLink: Equatable {
        let url: URL
        let link: PreviewLink
    }

    /// A one-time launch link for the Safari sheet: held only while it shows.
    struct LaunchPage: Identifiable {
        let id = UUID()
        let url: URL
    }

    private(set) var relay: Bool?
    private(set) var agent: AgentSupport = .checking
    /// The port hints of the last answer; nil before the first one.
    private(set) var candidates: [PreviewCandidate]?
    private(set) var listFailed = false
    /// The port whose preview is opening; every Open waits for it.
    private(set) var openingPort: Int?
    private(set) var stoppingGrant: String?
    var error: String?
    var portError: String?
    var link: PendingLink?
    var sheetOpen = false
    var launchPage: LaunchPage?

    let sessionId: String
    @ObservationIgnored private let repository: PreviewRepository
    @ObservationIgnored private let agentId: String?
    /// The connected agent's `strict_mode` in the agent list.
    @ObservationIgnored private let agentStrict: @MainActor () -> Bool
    @ObservationIgnored private let accessBlocked: @MainActor () -> Bool
    @ObservationIgnored private var probe: Task<Void, Never>?

    init(
        repository: PreviewRepository,
        agentId: String?,
        sessionId: String,
        agentStrict: @escaping @MainActor () -> Bool,
        accessBlocked: @escaping @MainActor () -> Bool
    ) {
        self.repository = repository
        self.agentId = agentId
        self.sessionId = sessionId
        self.agentStrict = agentStrict
        self.accessBlocked = accessBlocked
    }

    convenience init(container: AppContainer, sessionId: String) {
        let agents = container.agentRepository
        let access = container.secureChannelStatus
        let agentId = container.tokenStore.getAgentId()
        self.init(
            repository: container.previewRepository,
            agentId: agentId,
            sessionId: sessionId,
            agentStrict: { agents.currentAgents.first(where: { $0.agent_id == agentId })?.strict_mode == true },
            accessBlocked: {
                guard access.isReady, let agentId else { return false }
                return access.isBlocked(agentId)
            }
        )
    }

    var strictMode: Bool { agentStrict() }

    /// This device has no access to the computer: nothing is asked or offered
    /// here, and the notice of the session screen says why.
    var blocked: Bool { accessBlocked() }

    /// The relay offers previews: the session's `⋯` menu shows "Preview…".
    var menuVisible: Bool { relay == true && !blocked }

    /// Chat links to a loopback port offer "Open preview".
    var linksOffered: Bool { menuVisible && agent == .yes && !strictMode }

    var content: Content {
        if strictMode { return .strict }
        switch agent {
        case .checking: return .checking
        case .unreachable: return .unreachable
        case .no: return .outdated
        case .yes: break
        }
        let snapshot = repository.state
        if let snapshot, !snapshot.enabled {
            switch snapshot.reason {
            case PreviewsResponse.reasonPreviewsOff: return .off
            case PreviewsResponse.reasonStrictMode: return .strict
            default: return .relayUnsupported
            }
        }
        guard let snapshot, let candidates else { return listFailed ? .unreachable : .checking }
        return .ready(candidates: candidates, grants: snapshot.grants)
    }

    /// Asks the relay and the agent again while either is not known; the
    /// screen calls it each time it comes on screen, and when this device gets
    /// access to the computer. One at a time.
    func refresh() async {
        guard agentId != nil, !blocked, !(relay == true && agent == .yes) else { return }
        if let probe { return await probe.value }
        let task = Task { @MainActor in
            defer { self.probe = nil }
            let relaySupport = try? await self.repository.relaySupported()
            self.relay = relaySupport
            guard relaySupport == true else { return }
            if self.agent != .yes { self.agent = .checking }
            do {
                self.agent = try await self.repository.agentSupported() ? .yes : .no
            } catch {
                self.agent = .unreachable
            }
        }
        probe = task
        await task.value
    }

    func openSheet() {
        error = nil
        portError = nil
        candidates = nil
        listFailed = false
        sheetOpen = true
        Task { await refresh() }
    }

    /// Every way the sheet closes: a refusal shown in it must not come back as the screen's alert.
    func closeSheet() {
        sheetOpen = false
        error = nil
        portError = nil
    }

    /// Reads the list while the sheet is open and no preview covers it (the
    /// caller's `.task(id:)` scopes it and starts it again when Safari closes).
    func pollWhileOpen() async {
        while sheetOpen, agent == .yes, launchPage == nil, !Task.isCancelled {
            await loadList()
            try? await Task.sleep(nanoseconds: Self.sheetPollSeconds * 1_000_000_000)
        }
    }

    /// The Retry of the unreachable state: the agent probe, then the list.
    func retry() {
        listFailed = false
        Task {
            if agent == .yes { await loadList() } else { await refresh() }
        }
    }

    /// The "Another port…" field: checked here, so the agent never sees a port out of range.
    func openTypedPort(_ text: String) {
        guard let port = PreviewLinks.parsePort(text) else {
            portError = PreviewCopy.portOutOfRange
            return
        }
        open(port: port, path: nil)
    }

    /// Makes (or reuses) the grant for `port`, asks the relay for a launch
    /// link and shows it in Safari, never in the app. A tapped chat link closes when it opens.
    func open(port: Int, path: String?) {
        guard openingPort == nil else { return }
        openingPort = port
        error = nil
        portError = nil
        Task {
            defer { openingPort = nil }
            do {
                let url = try await repository.launchURL(port: port, sessionId: sessionId, path: path)
                link = nil
                launchPage = LaunchPage(url: url)
            } catch {
                fail(error, port: port)
            }
        }
    }

    func stop(_ grant: PreviewGrant) {
        guard stoppingGrant == nil else { return }
        stoppingGrant = grant.id
        error = nil
        Task {
            do {
                try await repository.stop(grantId: grant.id)
            } catch {
                fail(error, port: grant.port)
            }
            stoppingGrant = nil
            await loadList()
        }
    }

    /// A tapped chat link: true when it points at a dev server and this screen offers previews.
    func handle(_ url: URL) -> Bool {
        guard linksOffered, let match = PreviewLinks.match(url) else { return false }
        error = nil
        link = PendingLink(url: url, link: match)
        return true
    }

    func openLinkPreview() {
        guard let link else { return }
        open(port: link.link.port, path: link.link.path)
    }

    func dismissLink() {
        guard openingPort == nil else { return }
        link = nil
        error = nil
    }

    private func fail(_ error: Error, port: Int) {
        guard !blocked else {
            link = nil
            return
        }
        self.error = PreviewCopy.errorText(error, port: port)
    }

    private func loadList() async {
        do {
            let answer = try await repository.list(sessionId: sessionId)
            candidates = answer.candidates
            listFailed = false
        } catch {
            listFailed = true
        }
    }
}
