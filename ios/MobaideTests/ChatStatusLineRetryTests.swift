import XCTest
@testable import Mobaide

/// `ChatStatusLine` while the running turn waits to retry a failed model call:
/// the wait replaces "Working" and "Background task" until a patch clears it.
@MainActor
final class ChatStatusLineRetryTests: XCTestCase {

    /// A model on a live socket whose snapshot state is `stateJSON` (without braces).
    private func liveModel(stateJSON: String) async throws -> (ChatSessionModel, FakeWebSocketConnection) {
        let factory = FakeWebSocketTransportFactory()
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let tracker = ForegroundSessionTracker()
        let model = ChatSessionModel(
            sessionId: "chat-1",
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore,
            foregroundSessionTracker: tracker,
            reviewPrompt: TerminalTestSupport.reviewPrompt(
                preferencesStore: TerminalTestSupport.isolatedPreferencesStore(),
                foregroundSessionTracker: tracker
            )
        )
        model.markVisible()
        let connection = try await factory.connection(1)
        connection.emit(.opened)
        emit(connection, #"{"t":"snapshot","epoch":"e1","seq":1,"truncated":false,"state":{"#
            + stateJSON + #"},"items":[]}"#)
        await waitUntil { model.isLive && model.phase == .running }
        return (model, connection)
    }

    private func emit(_ connection: FakeWebSocketConnection, _ frame: String) {
        connection.emit(.binary(Data([ChatFrameType.agent]) + Data(frame.utf8)))
    }

    private func patch(_ connection: FakeWebSocketConnection, seq: Int, _ patchJSON: String) {
        emit(connection, #"{"t":"events","epoch":"e1","seq":\#(seq),"events":[{"seq":\#(seq),"type":"state","patch":{"#
            + patchJSON + #"}}]}"#)
    }

    func testARetryWaitReplacesTheRunningLineUntilAPatchClearsIt() async throws {
        let (model, connection) = try await liveModel(stateJSON: #""status":"running","background":"waiting","#
            + #""retry":{"attempt":2,"retry_at":"2026-11-07T17:05:00+00:00","reason":"rate_limit"}"#)
        defer { model.disconnect() }

        let waiting = ChatStatusLine.text(for: model, now: nil).text
        XCTAssertTrue(waiting.hasPrefix("Retry 2 at "), waiting)

        patch(connection, seq: 2, #""retry":{"attempt":3,"reason":"quota","message":"Gateway timeout"}"#)
        await waitUntil { model.state.retry?.attempt == 3 }
        XCTAssertEqual(ChatStatusLine.text(for: model, now: nil).text, "Retry 3 · Model error")

        patch(connection, seq: 3, #""retry":{"attempt":4,"reason":"quota"}"#)
        await waitUntil { model.state.retry?.attempt == 4 }
        XCTAssertEqual(ChatStatusLine.text(for: model, now: nil).text, "Retry 4 · Model error")

        patch(connection, seq: 4, #""retry":null"#)
        await waitUntil { model.state.retry == nil }
        XCTAssertEqual(ChatStatusLine.text(for: model, now: nil).text, "Background task")
    }
}
