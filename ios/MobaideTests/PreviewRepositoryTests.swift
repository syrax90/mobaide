import XCTest
@testable import Mobaide

/// `PreviewRepository`: the `previews.changed` snapshot and which answer
/// wins, the relay and agent capability probes and what they keep, and the
/// Open flow (grant, then the relay's one-time link, never a non-web link).
@MainActor
final class PreviewRepositoryTests: XCTestCase {
    private let agentId = PreviewTestStack.agentId
    private let proxy = PreviewTestStack.proxy

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeStack() -> PreviewTestStack { PreviewTestStack() }

    private func connectedEvents(_ stack: PreviewTestStack) async throws -> FakeWebSocketConnection {
        try await stack.connectedEvents()
    }

    private func grant(_ id: String, port: Int) -> PreviewGrant { PreviewTestStack.grant(id, port: port) }

    private func json(_ value: some Encodable) throws -> String { try PreviewTestStack.json(value) }

    private func changedEnvelope(_ payload: PreviewsChangedPayload) throws -> String {
        try PreviewTestStack.changedEnvelope(payload)
    }

    private func versionJSON(capabilities: String) -> String { PreviewTestStack.versionJSON(capabilities: capabilities) }

    private func body(_ index: Int) throws -> JSONValue {
        try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[index])
    }

    // MARK: - Snapshot

    func testAPreviewsChangedSnapshotShowsAndLeavingTheConnectedStateDropsIt() async throws {
        let stack = makeStack()
        let connection = try await connectedEvents(stack)
        let snapshot = PreviewsChangedPayload(enabled: true, reason: nil, grants: [grant("g1", port: 5173)])

        connection.emit(.text(try changedEnvelope(snapshot)))
        await waitUntil { stack.repository.state == snapshot }
        XCTAssertEqual(stack.repository.state, snapshot)

        await stack.session.sessionManager.agentDisconnect()
        await waitUntil { stack.repository.state == nil }

        XCTAssertNil(stack.repository.state, "no grant of the computer before may stay on screen")
    }

    func testListKeepsTheAgentsAnswerButASnapshotThatLandsMeanwhileWins() async throws {
        let stack = makeStack()
        let connection = try await connectedEvents(stack)
        try StubURLProtocol.enqueue(
            status: 200,
            body: json(PreviewsResponse(enabled: false, reason: "previews_off", grants: [], candidates: []))
        )

        try await stack.repository.list(sessionId: "s1")

        XCTAssertEqual(
            stack.repository.state,
            PreviewsChangedPayload(enabled: false, reason: "previews_off", grants: [])
        )
        let request = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.absoluteString, "\(proxy)/api/previews?session_id=s1")

        let candidate = PreviewCandidate(port: 5173, process_name: "node", session_id: "s1")
        try StubURLProtocol.enqueue(
            status: 200,
            body: json(PreviewsResponse(enabled: true, reason: nil, grants: [], candidates: [candidate]))
        )
        StubURLProtocol.hold = { $0.httpMethod == "GET" }
        let listing = Task { try await stack.repository.list(sessionId: "s1") }
        await waitUntil { StubURLProtocol.requests.count == 2 }
        let pushed = PreviewsChangedPayload(
            enabled: true, reason: nil, grants: [grant("g1", port: 5173), grant("g2", port: 3000)]
        )
        connection.emit(.text(try changedEnvelope(pushed)))
        await waitUntil { stack.repository.state == pushed }
        StubURLProtocol.releaseHeld()
        let late = try await listing.value

        XCTAssertEqual(late.candidates, [candidate], "the sheet still gets the port hints of the answer")
        XCTAssertEqual(stack.repository.state, pushed, "an answer older than the snapshot must not overwrite it")
    }

    // MARK: - Capabilities

    func testTheRelayIsAskedOncePerRelayURL() async throws {
        let stack = makeStack()
        StubURLProtocol.enqueue(status: 200, body: versionJSON(capabilities: #"{"preview":true}"#))

        let first = try await stack.repository.relaySupported()
        let cached = try await stack.repository.relaySupported()
        stack.address.address = RelayRouting.AgentAddress(relayServerURL: "https://other.test", agentId: agentId)
        StubURLProtocol.enqueue(status: 200, body: versionJSON(capabilities: "{}"))
        let other = try await stack.repository.relaySupported()
        stack.address.address = nil
        let noRelay = try await stack.repository.relaySupported()

        XCTAssertTrue(first)
        XCTAssertTrue(cached)
        XCTAssertFalse(other)
        XCTAssertFalse(noRelay)
        XCTAssertEqual(
            StubURLProtocol.requests.map { $0.url?.absoluteString },
            ["https://relay.test/api/version", "https://other.test/api/version"]
        )
    }

    func testAnAgentIsAskedAgainUntilItOffersEverything() async throws {
        let stack = makeStack()
        // An agent update can add previews, and the consent of strict mode.
        for capabilities in ["{}", #"{"preview":true}"#, #"{"preview":true,"agent_settings":{"previews_strict":true}}"#] {
            StubURLProtocol.enqueue(status: 200, body: versionJSON(capabilities: capabilities))
        }

        var answers: [PreviewRepository.AgentSupport] = []
        for _ in 0..<4 { answers.append(try await stack.repository.agentSupport()) }

        let full = PreviewRepository.AgentSupport(offered: true, strictOptIn: true)
        XCTAssertEqual(answers, [.init(), .init(offered: true, strictOptIn: false), full, full])
        XCTAssertEqual(
            StubURLProtocol.requests.map { $0.url?.absoluteString },
            Array(repeating: "\(proxy)/api/version", count: 3)
        )
    }

    // MARK: - Open

    func testOpenMakesTheGrantThenAsksTheRelayForAOneTimeLink() async throws {
        let stack = makeStack()
        let link = "https://abc.preview.test/__mobaide/launch?code=c1"
        try StubURLProtocol.enqueue(status: 201, body: json(grant("g1", port: 5173)))
        StubURLProtocol.enqueue(status: 200, body: #"{"url":"\#(link)","expires_in":60}"#)

        let url = try await stack.repository.launchURL(port: 5173, sessionId: "s1", path: "/path?x=1")

        XCTAssertEqual(url.absoluteString, link)
        let requests = StubURLProtocol.requests
        XCTAssertEqual(requests.map(\.httpMethod), ["POST", "POST"])
        XCTAssertEqual(requests[0].url?.absoluteString, "\(proxy)/api/previews")
        XCTAssertEqual(try body(0), ["port": 5173, "session_id": "s1"])
        XCTAssertEqual(
            requests[1].url?.absoluteString,
            "https://relay.test/api/preview/agents/agent-1/grants/g1/launch",
            "the launch is the relay's own route, not an agent call under /proxy"
        )
        XCTAssertEqual(requests[1].value(forHTTPHeaderField: "Authorization"), "Bearer agent-token")
        XCTAssertEqual(try body(1), ["path": "/path?x=1"])
    }

    func testALaunchLinkThatIsNotAWebPageIsNeverReturned() async throws {
        let stack = makeStack()
        for link in ["javascript:alert(1)", "file:///etc/passwd"] {
            StubURLProtocol.reset()
            try StubURLProtocol.enqueue(status: 201, body: json(grant("g1", port: 5173)))
            StubURLProtocol.enqueue(status: 200, body: #"{"url":"\#(link)","expires_in":60}"#)

            do {
                let url = try await stack.repository.launchURL(port: 5173, sessionId: "s1", path: nil)
                XCTFail("\(link) was returned as \(url)")
            } catch {}
        }
    }

    func testARefusedOpenShowsItsOwnTextOrTheServersMessage() async throws {
        let stack = makeStack()
        let cases: [(body: String, expected: String)] = [
            (#"{"detail":{"code":"no_listener","message":"Nothing answered on port 5173."}}"#, "Nothing listens on port 5173."),
            (#"{"detail":{"code":"some_new_code","message":"The agent says no."}}"#, "The agent says no."),
        ]
        for (body, expected) in cases {
            StubURLProtocol.reset()
            StubURLProtocol.enqueue(status: 409, body: body)

            do {
                _ = try await stack.repository.launchURL(port: 5173, sessionId: "s1", path: nil)
                XCTFail("expected \(body) to throw")
            } catch {
                XCTAssertEqual(PreviewCopy.errorText(error, port: 5173), expected)
            }
            XCTAssertEqual(StubURLProtocol.requests.count, 1, "a refused grant asks the relay for no link")
        }
    }

    func testTheLaunchResponseNeverPrintsItsLink() {
        let launch = PreviewLaunchResponse(url: "https://abc.preview.test/__mobaide/launch?code=secret-code", expires_in: 60)
        let optional: PreviewLaunchResponse? = launch

        for text in [String(describing: launch), String(reflecting: launch), "\(launch)", String(describing: optional)] {
            XCTAssertFalse(text.contains("secret-code"), text)
            XCTAssertFalse(text.contains("preview.test"), text)
        }
    }
}
