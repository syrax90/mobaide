import Foundation
import Observation

/// Stashes a destination that must wait for `.fullyConnected` and replays it
/// into the router on that transition. Two callers: a
/// tapped notification (its session's terminal, possibly on another agent —
/// a cold-start tap can arrive before auth/UI is ready, a warm tap navigates
/// immediately) and the terminal's sessions drawer (another agent's sessions
/// list, one of its sessions, or its create wizard over its list).
///
/// Replaying against a different connected agent would open a session that
/// agent cannot resolve, so a mismatch connects to the wanted agent first and
/// lets the resulting `fullyConnected` transition drive the navigation.
@MainActor
@Observable
final class DeepLinkCoordinator {
    private let router: Router
    private let authStates: @Sendable () -> AsyncStream<AuthState>
    private let connectedAgentId: @Sendable () -> String?
    private let switchAgent: @Sendable (String) async throws -> Void
    private let autoResumeClaim: AutoResumeClaim?
    /// Asks a fresh agent list whether the agent is online. nil: not asked.
    private let isAgentOnline: (@Sendable (String) async throws -> Bool)?
    private let sleeper: any Sleeper

    private(set) var pendingRoute: Route?
    private(set) var pendingAgentId: String?
    /// The pending route opens on top of the agent's sessions list, so Back
    /// from it lands there.
    @ObservationIgnored private var pendingOverList = false
    /// The pending route came from the sessions drawer, so a live connection
    /// is at stake: the switch checks first that the agent is still online.
    @ObservationIgnored private var pendingFromDrawer = false

    /// The stashed notification tap's session, when that is what is pending.
    var pendingSessionId: String? {
        if case .sessionDetail(let sessionId) = pendingRoute { return sessionId }
        return nil
    }
    /// True while connecting to a tapped alert's agent. Surfaced by `RootView`:
    /// the switch clears the navigation stack and takes a network round trip,
    /// and an unexplained wait on the agent list reads as the very "tapping did
    /// nothing" symptom this coordinator exists to fix.
    private(set) var isSwitchingAgent = false
    /// Set when a switch failed or was refused; `RootView` surfaces it as a
    /// toast and clears it. The text says whether the user is still connected.
    private(set) var switchError: String?

    @ObservationIgnored private var latestAuthState: AuthState
    @ObservationIgnored private var subscription: Task<Void, Never>?
    @ObservationIgnored private var switchTask: Task<Void, Never>?
    /// One switch attempt per stashed tap. `switchAgent` cycles the auth state
    /// through `userOnly` back to `fullyConnected` itself, which re-enters
    /// `replayIfReady()` — without this a failing switch would restart forever.
    @ObservationIgnored private var switchAttempted = false
    /// The root screens on screen, nil until `RootView` reports one. A set, so
    /// a repeated report or a login (new root shown before the old is gone)
    /// cannot skew it. An empty stack with no root on screen is a clear still
    /// on its way out: the landing waits (see `RootView`).
    @ObservationIgnored private var rootsOnScreen: Set<Route>?
    /// Ends the landing's wait for the root after `rootWaitLimit`. A root
    /// that never reports would otherwise hold the landing until some later,
    /// unrelated return to the root, and open it then.
    @ObservationIgnored private var rootWait: Task<Void, Never>?

    /// How long a landing waits for the root screen to come back.
    static let rootWaitLimit: Duration = .seconds(1)

    init(
        router: Router,
        authStates: @escaping @Sendable () -> AsyncStream<AuthState>,
        initialAuthState: AuthState,
        connectedAgentId: @escaping @Sendable () -> String?,
        switchAgent: @escaping @Sendable (String) async throws -> Void,
        autoResumeClaim: AutoResumeClaim? = nil,
        isAgentOnline: (@Sendable (String) async throws -> Bool)? = nil,
        sleeper: any Sleeper = ContinuousSleeper()
    ) {
        self.router = router
        self.authStates = authStates
        self.latestAuthState = initialAuthState
        self.connectedAgentId = connectedAgentId
        self.switchAgent = switchAgent
        self.autoResumeClaim = autoResumeClaim
        self.isAgentOnline = isAgentOnline
        self.sleeper = sleeper
    }

    func start() {
        guard subscription == nil else { return }
        let states = authStates()
        subscription = Task { [weak self] in
            for await state in states {
                guard let self else { break }
                self.onAuthState(state)
            }
        }
    }

    /// The IDs come from outside the app. A session ID that could change the
    /// shape of a route, or an agent ID that is not valid, drops the tap.
    func handleTap(sessionId: String, agentId: String?) {
        guard !sessionId.isBlank, WireID.isValidSessionId(sessionId) else { return }
        let agent = agentId.flatMap { $0.isBlank ? nil : $0 }
        if let agent, !WireID.isValidAgentId(agent) { return }
        stash(.sessionDetail(sessionId: sessionId), agentId: agent)
    }

    /// The sessions drawer's agent switch: connect to `agentId` and land on
    /// its sessions list.
    func openSessions(ofAgent agentId: String) {
        guard WireID.isValidAgentId(agentId) else { return }
        stash(.sessionList, agentId: agentId, fromDrawer: true)
    }

    /// The sessions drawer's row of another agent: connect to it and open the
    /// session over its sessions list.
    func openSession(_ sessionId: String, ofAgent agentId: String) {
        guard WireID.isValidSessionId(sessionId), WireID.isValidAgentId(agentId) else { return }
        stash(.sessionDetail(sessionId: sessionId), agentId: agentId, overList: true, fromDrawer: true)
    }

    /// The sessions drawer's "+" on another agent, or on one of its
    /// workspaces: connect to it and open the wizard over its sessions list.
    func openCreateSession(ofAgent agentId: String, workspace: String?) {
        guard WireID.isValidAgentId(agentId) else { return }
        stash(.createSession(workspace: workspace), agentId: agentId, overList: true, fromDrawer: true)
    }

    private func stash(_ route: Route, agentId: String?, overList: Bool = false, fromDrawer: Bool = false) {
        pendingRoute = route
        pendingAgentId = agentId
        pendingOverList = overList
        pendingFromDrawer = fromDrawer
        // A new request supersedes the previous one's verdict, but never cancels
        // a switch already in flight: that call is mid-way through rewriting
        // the agent credentials. It finishes, then replays against these ids.
        switchAttempted = false
        endRootWait()
        claimAutoResume(agentId: agentId, overList: overList)
        replayIfReady()
    }

    /// A switch that opens something over the new agent's list spends that
    /// list's auto-resume, so Back does not bounce the user into a session.
    /// Any other switch leaves it to resume. Set before the switch: the list
    /// can be built as soon as it lands.
    private func claimAutoResume(agentId: String?, overList: Bool) {
        guard let agentId, agentId != connectedAgentId() else { return }
        if overList {
            autoResumeClaim?.claim(agentId: agentId)
        } else {
            autoResumeClaim?.clear()
        }
    }

    func clearSwitchError() { switchError = nil }

    func rootDidAppear(_ root: Route) {
        rootsOnScreen = (rootsOnScreen ?? []).union([root])
        endRootWait()
        replayIfReady()
    }

    func rootDidDisappear(_ root: Route) {
        rootsOnScreen = (rootsOnScreen ?? []).subtracting([root])
    }

    private func onAuthState(_ state: AuthState) {
        latestAuthState = state
        // Drop a stashed tap on logout so it can't replay for the next account.
        if state == .unauthenticated {
            switchTask?.cancel()
            switchTask = nil
            isSwitchingAgent = false
            clearPendingTap()
            autoResumeClaim?.clear()
            switchError = nil
        }
        replayIfReady()
    }

    private func clearPendingTap() {
        pendingRoute = nil
        pendingAgentId = nil
        pendingOverList = false
        pendingFromDrawer = false
        switchAttempted = false
        endRootWait()
    }

    /// Navigate the pending route once fully connected *and* connected to the
    /// agent it belongs to. Clears the stash *before* navigating so a later
    /// auth re-emit cannot double-navigate, and skips if the session detail is
    /// already on top (Android `launchSingleTop` parity).
    private func replayIfReady(rootWaitOver: Bool = false) {
        guard let route = pendingRoute else { return }
        // Other computers' alerts also show with no agent connected. Nothing
        // else is connecting then, so a tap that names an agent connects to it
        // now rather than taking over the user's next connect.
        if latestAuthState == .userOnly, let wanted = pendingAgentId {
            startAgentSwitch(to: wanted)
            return
        }
        guard latestAuthState == .fullyConnected else { return }
        if let wanted = pendingAgentId, wanted != connectedAgentId() {
            startAgentSwitch(to: wanted)
            return
        }
        if router.path.isEmpty, rootsOnScreen?.isEmpty == true, !rootWaitOver {
            waitForRoot()
            return
        }
        let overList = pendingOverList
        clearPendingTap()
        switch route {
        case .sessionList:
            // The switch cleared the stack onto the agent list; when it did not
            // (same agent, or the transitions coalesced), this still lands on
            // the list rather than stacking a second one.
            router.popTo(.sessionList)
        default:
            if overList {
                router.popTo(.sessionList)
                router.navigate(to: route)
                return
            }
            if router.path.last == route { return }
            router.navigate(to: route)
        }
    }

    private func waitForRoot() {
        guard rootWait == nil else { return }
        rootWait = Task { [weak self, sleeper] in
            try? await sleeper.sleep(for: Self.rootWaitLimit)
            guard !Task.isCancelled, let self else { return }
            self.rootWait = nil
            self.replayIfReady(rootWaitOver: true)
        }
    }

    private func endRootWait() {
        rootWait?.cancel()
        rootWait = nil
    }

    private func startAgentSwitch(to agentId: String) {
        guard switchTask == nil, !switchAttempted else { return }
        switchAttempted = true
        isSwitchingAgent = true
        // The switch drops the live connection before it can fail, and the
        // cached `online` flag can be stale. So a drawer tap asks a fresh
        // agent list first, as Android does. An alert tap has no such check.
        let onlineCheck = pendingFromDrawer ? isAgentOnline : nil
        switchTask = Task { [weak self, switchAgent] in
            if let onlineCheck, let refusal = await Self.refusal(of: agentId, onlineCheck: onlineCheck) {
                guard !Task.isCancelled else { return }
                self?.finishSwitch(for: agentId, failure: refusal)
                return
            }
            do {
                try await switchAgent(agentId)
            } catch {
                guard !Task.isCancelled else { return }
                // Name the recovery: `connectAgentViaRelay` disconnects before
                // it can fail, so the user is now on the agent list with nothing
                // connected.
                self?.finishSwitch(
                    for: agentId,
                    failure: "Couldn’t connect to this agent: "
                        + "\(ErrorText.message(for: error)). Pick an agent to reconnect."
                )
                return
            }
            guard !Task.isCancelled else { return }
            // A successful switch ends in `markAgentConnected()`, so the auth
            // stream has usually replayed already and found the stash empty;
            // this covers the case where it has not.
            self?.finishSwitch(for: agentId, failure: nil)
        }
    }

    /// Why the switch must not start, or nil when the agent is online. The
    /// current connection is still up in both refusals.
    private static func refusal(
        of agentId: String,
        onlineCheck: @Sendable (String) async throws -> Bool
    ) async -> String? {
        do {
            return try await onlineCheck(agentId) ? nil : "That computer is offline or no longer paired."
        } catch {
            return "Failed to connect: \(ErrorText.message(for: error))"
        }
    }

    private func finishSwitch(for agentId: String, failure: String?) {
        switchTask = nil
        isSwitchingAgent = false
        // A tap that landed mid-switch has already replaced the stash. Its ids
        // are the live ones, so re-evaluate for them rather than clearing them
        // on this older switch's verdict.
        guard pendingAgentId == agentId else {
            switchAttempted = false
            replayIfReady()
            return
        }
        guard let failure else {
            replayIfReady()
            return
        }
        clearPendingTap()
        autoResumeClaim?.clear()
        switchError = failure
    }
}
