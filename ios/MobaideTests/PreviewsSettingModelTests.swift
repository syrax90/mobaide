import XCTest
@testable import Mobaide

/// `PreviewsSettingModel`: the open previews of the computer in the agent
/// settings. Which session opened each one, Stop for a preview whose session
/// is closed, a refused Stop, and a read that failed or was cancelled. And the
/// consent of a strict computer, which goes out only after the user accepted.
@MainActor
final class PreviewsSettingModelTests: XCTestCase {
    private let ofLiveSession = PreviewsSettingModelTests.grant("g-live", port: 3000, session: "s-live")
    private let ofClosedSession = PreviewsSettingModelTests.grant("g-orphan", port: 5173, session: "s-closed")
    private let liveSession =
        #"{"session_id":"s-live","state":"running","created_at":"2026-12-15T09:00:00Z","title":"Fix the header"}"#

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private nonisolated static func grant(_ id: String, port: Int, session: String) -> PreviewGrant {
        PreviewGrant(
            id: id,
            port: port,
            session_id: session,
            created_at: "2026-12-15T10:00:00Z",
            last_used_at: nil,
            expires_at: "2026-12-15T12:00:00Z"
        )
    }

    /// The model of an agent, by default with its switch on, and the events socket of the agent.
    private func makeModel(
        _ stack: PreviewTestStack,
        strictOptIn: Bool = false,
        allowed: Bool = true
    ) async throws -> (PreviewsSettingModel, FakeWebSocketConnection) {
        let sessions = SessionRepository(
            agentAPI: stack.agentAPI,
            agentEventBus: stack.bus,
            terminalSessionStore: TerminalTestSupport.store(stack.session),
            sessionManager: stack.session.sessionManager
        )
        sessions.start()
        let connection = try await stack.connectedEvents()
        let settings = AgentSettingsRepository(
            agentAPI: stack.agentAPI,
            agentEventBus: stack.bus,
            sessionManager: stack.session.sessionManager
        )
        StubURLProtocol.enqueue(
            status: 200,
            body: PreviewTestStack.versionJSON(
                capabilities: #"{"preview":true,"agent_settings":{"keep_awake":true,"previews":true,"previews_strict":\#(strictOptIn)}}"#
            )
        )
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"keep_awake":{"enabled":false,"state":"off","message":null},"antigravity":null,"previews":{"allowed":\#(allowed)}}"#
        )
        _ = try await settings.probeCapabilities()
        try await settings.setPreviewsAllowed(allowed)
        let model = PreviewsSettingModel(
            repository: settings,
            previewRepository: stack.repository,
            sessionRepository: sessions,
            agentName: "Work Mac"
        )
        XCTAssertTrue(model.visible)
        return (model, connection)
    }

    private func enqueueList(_ grants: [PreviewGrant]) throws {
        StubURLProtocol.enqueue(
            status: 200,
            body: try PreviewTestStack.json(PreviewsResponse(enabled: true, reason: nil, grants: grants, candidates: []))
        )
    }

    private func changed(_ grants: [PreviewGrant]) throws -> String {
        try PreviewTestStack.changedEnvelope(PreviewsChangedPayload(enabled: true, reason: nil, grants: grants))
    }

    private func rows(_ model: PreviewsSettingModel) -> [PreviewsSettingModel.OpenPreview] {
        guard case .open(let previews) = model.content else { return [] }
        return previews
    }

    func testThePreviewOfAClosedSessionIsNamedOnceTheListCameAndCanBeStopped() async throws {
        let (model, connection) = try await makeModel(PreviewTestStack())
        try enqueueList([ofLiveSession, ofClosedSession])
        let observing = Task { await model.observe() }
        defer { observing.cancel() }
        await waitUntil { rows(model).count == 2 }
        XCTAssertEqual(rows(model).map(\.session), [nil, nil], "without a session list nothing says that a session is closed")

        connection.emit(.text(#"{"type":"sessions.changed","payload":{"sessions":[\#(liveSession)]}}"#))
        await waitUntil { rows(model).last?.session != nil }
        XCTAssertEqual(rows(model).map(\.session), ["Fix the header", PreviewCopy.sessionClosed])

        StubURLProtocol.enqueue(status: 204, body: "")
        try enqueueList([ofLiveSession])
        let asked = StubURLProtocol.requests.count
        model.stop(try XCTUnwrap(rows(model).last))
        await waitUntil { model.stoppingId == nil }

        let request = StubURLProtocol.requests[asked]
        XCTAssertEqual(request.httpMethod, "DELETE")
        XCTAssertEqual(request.url?.absoluteString, "\(PreviewTestStack.proxy)/api/previews/g-orphan")
        XCTAssertEqual(rows(model).map(\.id), ["g-live"])
        XCTAssertNil(model.stopError)
    }

    func testARefusedStopSaysWhyUntilItsPreviewIsGone() async throws {
        let (model, connection) = try await makeModel(PreviewTestStack())
        let cases: [(status: Int, code: String, text: String?)] = [
            (403, "secure_channel_required", PreviewCopy.secureFirstSetting),
            (500, "internal", PreviewCopy.stopFailed(5173)),
            // Closed already, from another device or by its time limit.
            (404, "grant_not_found", nil),
        ]

        for (status, code, text) in cases {
            connection.emit(.text(try changed([ofLiveSession, ofClosedSession])))
            await waitUntil { rows(model).count == 2 }
            StubURLProtocol.enqueue(status: status, body: #"{"detail":{"code":"\#(code)","message":"No."}}"#)
            try enqueueList([ofLiveSession, ofClosedSession])
            model.stop(try XCTUnwrap(rows(model).last))
            await waitUntil { model.stoppingId == nil }
            XCTAssertEqual(model.stopError, text, code)

            // A Stop whose answer was lost still closed the preview.
            connection.emit(.text(try changed([ofLiveSession])))
            await waitUntil { rows(model).count == 1 }
            XCTAssertNil(model.stopError, code)
        }
    }

    func testAStrictComputerGetsTheConsentOnlyAfterTheUserAccepted() async throws {
        let (model, _) = try await makeModel(PreviewTestStack())
        let before = StubURLProtocol.bodies.count
        let ask = #"{"detail":{"code":"unencrypted_consent_required","message":"Not encrypted."}}"#
        func sent() throws -> [JSONValue] {
            try StubURLProtocol.bodies.dropFirst(before).map { try WireJSON.decoder().decode(JSONValue.self, from: $0) }
        }

        StubURLProtocol.enqueue(status: 409, body: ask)
        model.setAllowed(true)
        await waitUntil { model.asking }
        XCTAssertTrue(model.asking)
        model.dismissConsent()
        model.confirmConsent()

        XCTAssertFalse(model.asking)
        XCTAssertNil(model.saving)
        XCTAssertEqual(try sent(), [["allowed": true]])

        StubURLProtocol.enqueue(status: 409, body: ask)
        model.setAllowed(true)
        await waitUntil { model.asking }
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"keep_awake":{"enabled":false,"state":"off","message":null},"antigravity":null,"previews":{"allowed":true}}"#
        )
        model.confirmConsent()
        await waitUntil { model.saving == nil }

        XCTAssertEqual(try sent(), [["allowed": true], ["allowed": true], ["allowed": true, "accept_unencrypted": true]])
        XCTAssertTrue(model.allowed)
        XCTAssertFalse(model.asking)
        XCTAssertNil(model.saveError)
    }

    func testStrictModeIsTheReasonShownUnlessTheSwitchOffSaysIt() async throws {
        let cases: [(name: String, strictOptIn: Bool, allowed: Bool, content: PreviewsSettingModel.Content)] = [
            ("an agent from before the consent", false, false, .strict),
            ("without the consent", true, false, .hidden),
            ("with the consent, on an older relay", true, true, .strict),
        ]

        for (name, strictOptIn, allowed, content) in cases {
            StubURLProtocol.reset()
            let stack = PreviewTestStack()
            let (model, connection) = try await makeModel(stack, strictOptIn: strictOptIn, allowed: allowed)
            connection.emit(.text(try PreviewTestStack.changedEnvelope(
                PreviewsChangedPayload(enabled: false, reason: PreviewsResponse.reasonStrictMode, grants: [])
            )))
            await waitUntil { stack.repository.state != nil }
            XCTAssertNotNil(stack.repository.state, name)
            XCTAssertEqual(model.content, content, name)
        }
    }

    func testAFailedReadIsUnreachableUntilTheListComesButACancelledReadIsNot() async throws {
        let (model, connection) = try await makeModel(PreviewTestStack())
        StubURLProtocol.hold = { $0.url?.path.hasSuffix("/api/previews") == true }
        let asked = StubURLProtocol.requests.count
        let left = Task { await model.observe() }
        await waitUntil { StubURLProtocol.requests.count == asked + 1 }
        XCTAssertEqual(StubURLProtocol.requests.count, asked + 1, "the read is in flight")
        left.cancel()
        await left.value
        XCTAssertEqual(model.content, .hidden, "the screen went away; the computer did not fail")

        StubURLProtocol.hold = nil
        StubURLProtocol.enqueue(status: 502, body: #"{"detail":"Agent is offline"}"#)
        let observing = Task { await model.observe() }
        defer { observing.cancel() }
        await waitUntil { model.content == .unreachable }
        XCTAssertEqual(model.content, .unreachable)

        connection.emit(.text(try changed([ofClosedSession])))
        await waitUntil { rows(model).count == 1 }
        XCTAssertEqual(rows(model).map(\.id), ["g-orphan"])
    }
}
