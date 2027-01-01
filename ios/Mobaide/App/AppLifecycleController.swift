import SwiftUI
import UIKit

/// Bridges `scenePhase` to the notification pipeline. Backgrounding keeps the
/// events sockets up for `grace`, then runs `onSuspend` before iOS suspends the
/// app; foregrounding reconciles missed attention and refreshes the live bus.
@MainActor
final class AppLifecycleController {
    /// Shorter than the ~30 s that iOS gives a background task.
    static let grace: Duration = .seconds(25)
    /// Time for a close frame to leave the phone before the app is suspended.
    static let closeFlush: Duration = .seconds(1)

    private let coordinator: AttentionCoordinator
    private let agentEventBus: AgentEventBus
    private let terminalSessionStore: TerminalSessionStore
    private let onSuspend: @Sendable () async -> Void
    private let onResume: @Sendable (_ mayHaveBeenSuspended: Bool) async -> Void
    private let sleeper: any Sleeper
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var graceTask: Task<Void, Never>?
    private var didEnterBackground = false
    /// The user came back and left again before `.active`, after a grace had
    /// ended: the new background task says nothing about that suspension.
    private var graceEndedEarlier = false

    init(
        coordinator: AttentionCoordinator,
        agentEventBus: AgentEventBus,
        terminalSessionStore: TerminalSessionStore,
        onSuspend: @escaping @Sendable () async -> Void = {},
        onResume: @escaping @Sendable (_ mayHaveBeenSuspended: Bool) async -> Void = { _ in },
        sleeper: any Sleeper = ContinuousSleeper()
    ) {
        self.onSuspend = onSuspend
        self.onResume = onResume
        self.sleeper = sleeper
        self.coordinator = coordinator
        self.agentEventBus = agentEventBus
        self.terminalSessionStore = terminalSessionStore
    }

    func handle(_ phase: ScenePhase) {
        switch phase {
        case .background:
            if didEnterBackground, backgroundTask == .invalid { graceEndedEarlier = true }
            didEnterBackground = true
            beginGrace()
            // The grace above deliberately holds the *events* socket up so a
            // late attention still posts. PTY streams are the opposite case:
            // nobody is reading them, and on cellular they are the expensive
            // ones. Each model still applies its own budget before detaching.
            terminalSessionStore.setAppActive(false)
        case .active:
            // iOS never suspends an app that still holds its background task.
            let mayHaveBeenSuspended = graceEndedEarlier || backgroundTask == .invalid
            endGrace()
            // Unconditional, unlike the reconcile below: a model suspended on
            // the way out has to be released even after an `.inactive` bounce
            // that never reached `.background`.
            terminalSessionStore.setAppActive(true)
            // Reconcile/reconnect only after a real background→foreground
            // resume. A transient `.inactive`→`.active` bounce (Control Center,
            // the notification shade, an app-switcher peek) never suspended the
            // app or severed the socket, so re-handshaking there is wasted churn.
            guard didEnterBackground else { return }
            didEnterBackground = false
            graceEndedEarlier = false
            // Route through the coordinator's cancellable slot so an agent-leave
            // teardown cancels this reconcile too — otherwise a slow snapshot
            // could re-post the previous agent's alerts after removeAll().
            coordinator.reconcileCancellable()
            Task { [agentEventBus, onResume, graceTask] in
                // A running `onSuspend` must not finish after `onResume`.
                await graceTask?.value
                await onResume(mayHaveBeenSuspended)
                await agentEventBus.forceReconnect()
            }
        default:
            break
        }
    }

    /// Hold the process up briefly so a `session.attention` arriving right
    /// after backgrounding still posts, then run `onSuspend` and let iOS
    /// suspend the app. The expiration handler is the fallback: it must return
    /// fast and cannot await, so it only ends the task.
    private func beginGrace() {
        endGrace()
        backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "attention-grace") { [weak self] in
            MainActor.assumeIsolated { self?.endGrace() }
        }
        guard backgroundTask != .invalid else { return }
        graceTask = Task { [weak self, sleeper, onSuspend] in
            guard (try? await sleeper.sleep(for: Self.grace)) != nil else { return }
            await onSuspend()
            guard (try? await sleeper.sleep(for: Self.closeFlush)) != nil, !Task.isCancelled else { return }
            self?.endGrace()
        }
    }

    private func endGrace() {
        graceTask?.cancel()
        guard backgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(backgroundTask)
        backgroundTask = .invalid
    }
}
