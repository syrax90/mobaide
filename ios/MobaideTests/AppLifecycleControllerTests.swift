import SwiftUI
import XCTest
@testable import Mobaide

/// The background grace: it gives up the user-events socket before iOS suspends
/// the app, and tells the resume whether a suspension was possible.
@MainActor
final class AppLifecycleControllerTests: XCTestCase {
    @MainActor
    private final class Recorder {
        var events: [String] = []
        var suspendGate: CheckedContinuation<Void, Never>?
    }

    /// Elapses at once without leaving the main actor, so the rest of the grace
    /// after `onSuspend`, the end of the background task included, runs in one
    /// turn.
    @MainActor
    private final class InstantSleeper: Sleeper {
        var elapses = true
        private let blocked = ManualSleeper()

        func sleep(for duration: Duration) async throws {
            if !elapses { try await blocked.sleep(for: duration) }
        }
    }

    private func makeController(
        _ recorder: Recorder,
        sleeper: any Sleeper,
        holdsSuspend: Bool = false
    ) -> AppLifecycleController {
        let harness = SessionHarness(userLoggedIn: true)
        return AppLifecycleController(
            coordinator: AttentionCoordinator(
                eventStream: { AsyncStream { $0.finish() } },
                otherAttentions: { AsyncStream { $0.finish() } },
                authStates: { AsyncStream { $0.finish() } },
                presenter: FakeAttentionPresenter(),
                snapshot: { [] },
                seen: AttentionSeenStore(
                    preferences: PreferencesStore(
                        defaults: UserDefaults(suiteName: "app-lifecycle-\(UUID().uuidString)")!
                    ),
                    agentKey: { nil }
                ),
                connectedAgentId: { nil }
            ),
            agentEventBus: AgentEventBus(
                webSocketFactory: .live(transportFactory: FakeWebSocketTransportFactory(), sleeper: RecordingSleeper()),
                sessionManager: harness.sessionManager,
                tokenStore: harness.tokenStore
            ),
            terminalSessionStore: TerminalTestSupport.store(harness),
            onSuspend: { @MainActor in
                if holdsSuspend {
                    await withCheckedContinuation { recorder.suspendGate = $0 }
                }
                recorder.events.append("suspended")
            },
            onResume: { @MainActor mayHaveBeenSuspended in
                recorder.events.append("resumed, may have been suspended: \(mayHaveBeenSuspended)")
            },
            sleeper: sleeper
        )
    }

    /// The resume closes the request channels only after a possible suspension:
    /// a close on a short switch failed the calls that still ran on them.
    func testAShortSwitchKeepsTheSocketAndReportsNoSuspension() async {
        let recorder = Recorder()
        let sleeper = ManualSleeper()
        let controller = makeController(recorder, sleeper: sleeper)

        controller.handle(.background)
        await waitUntil { sleeper.isWaiting }
        controller.handle(.active)
        await waitUntil { !recorder.events.isEmpty }

        XCTAssertEqual(recorder.events, ["resumed, may have been suspended: false"])
    }

    func testTheEndOfTheGraceSuspendsAndTheNextResumeReportsIt() async {
        let recorder = Recorder()
        let controller = makeController(recorder, sleeper: InstantSleeper())

        controller.handle(.background)
        await waitUntil { !recorder.events.isEmpty }
        controller.handle(.active)
        await waitUntil { recorder.events.count == 2 }

        XCTAssertEqual(recorder.events, ["suspended", "resumed, may have been suspended: true"])
    }

    /// The new grace still runs at the resume, but it says nothing about the
    /// suspension before it.
    func testAReturnToTheBackgroundKeepsAnEarlierSuspension() async {
        let recorder = Recorder()
        let sleeper = InstantSleeper()
        let controller = makeController(recorder, sleeper: sleeper)

        controller.handle(.background)
        await waitUntil { !recorder.events.isEmpty }
        sleeper.elapses = false
        controller.handle(.background)
        controller.handle(.active)
        await waitUntil { recorder.events.count == 2 }

        XCTAssertEqual(recorder.events, ["suspended", "resumed, may have been suspended: true"])
    }

    /// The other order would leave the socket closed while the app is in use.
    func testASuspendThatStillRunsEndsBeforeTheResume() async throws {
        let recorder = Recorder()
        let controller = makeController(recorder, sleeper: InstantSleeper(), holdsSuspend: true)

        controller.handle(.background)
        await waitUntil { recorder.suspendGate != nil }
        controller.handle(.active)
        for _ in 0..<20 { await Task.yield() }
        XCTAssertEqual(recorder.events, [])
        try XCTUnwrap(recorder.suspendGate).resume()
        await waitUntil { recorder.events.count == 2 }

        XCTAssertEqual(recorder.events, ["suspended", "resumed, may have been suspended: false"])
    }
}
