import XCTest
@testable import Mobaide

/// `PreviewModel`: which state the Preview sheet shows for each answer of
/// the relay, the agent and its previews list; when the menu and the chat-link
/// choice are offered; Retry; and that a bad port, a closed sheet or an open
/// Safari view asks the agent nothing.
@MainActor
final class PreviewModelTests: XCTestCase {
    @MainActor private final class Flag {
        var value = false
    }

    private let relayYes = PreviewTestStack.versionJSON(capabilities: #"{"preview":true}"#)
    private let relayNo = PreviewTestStack.versionJSON(capabilities: "{}")
    private let agentYes = PreviewTestStack.versionJSON(
        capabilities: #"{"preview":true,"agent_settings":{"previews":true,"previews_strict":true}}"#
    )
    /// Previews, but no way to allow them in strict mode.
    private let agentBeforeConsent = PreviewTestStack.versionJSON(capabilities: #"{"preview":true}"#)
    private let agentNo = PreviewTestStack.versionJSON(capabilities: "{}")
    private let candidate = PreviewCandidate(port: 5173, process_name: "node", session_id: "s1")

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeModel(_ stack: PreviewTestStack) -> PreviewModel {
        PreviewModel(repository: stack.repository, agentId: PreviewTestStack.agentId, sessionId: "s1")
    }

    private func list(
        enabled: Bool,
        reason: String? = nil,
        candidates: [PreviewCandidate] = [],
        grants: [PreviewGrant] = []
    ) throws -> String {
        try PreviewTestStack.json(PreviewsResponse(enabled: enabled, reason: reason, grants: grants, candidates: candidates))
    }

    /// The probe, then the sheet's poll task for one list read, as the sheet runs them.
    private func openSheet(_ model: PreviewModel) async {
        await model.refresh()
        model.sheetOpen = true
        guard model.agent == .yes else { return }
        let poll = Task { await model.pollWhileOpen() }
        await waitUntil { model.candidates != nil || model.listFailed }
        poll.cancel()
        await poll.value
    }

    func testTheSheetShowsTheStateOfTheAgentAndItsPreviews() async throws {
        let grant = PreviewTestStack.grant("g1", port: 3000)
        let enabled = try list(enabled: true, candidates: [candidate], grants: [grant])
        let strict = try list(enabled: false, reason: "strict_mode")
        let cases: [(name: String, agent: String, list: String?, expected: PreviewModel.Content)] = [
            ("older agent", agentNo, nil, .outdated),
            ("switch off", agentYes, try list(enabled: false, reason: "previews_off"), .off),
            ("strict mode", agentYes, strict, .strict(canAllow: true)),
            ("strict mode, agent from before the consent", agentBeforeConsent, strict, .strict(canAllow: false)),
            ("relay without previews", agentYes, try list(enabled: false, reason: "relay_unsupported"), .relayUnsupported),
            ("unknown reason", agentYes, try list(enabled: false, reason: "brand_new"), .relayUnsupported),
            ("enabled", agentYes, enabled, .ready(candidates: [candidate], grants: [grant])),
        ]
        for testCase in cases {
            StubURLProtocol.reset()
            StubURLProtocol.enqueue(status: 200, body: relayYes)
            StubURLProtocol.enqueue(status: 200, body: testCase.agent)
            if let body = testCase.list { StubURLProtocol.enqueue(status: 200, body: body) }
            let model = makeModel(PreviewTestStack())

            await openSheet(model)

            XCTAssertEqual(model.content, testCase.expected, testCase.name)
        }
    }

    func testAnUnreachableAgentIsAskedAgainOnRetry() async throws {
        let model = makeModel(PreviewTestStack())
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 502, body: #"{"detail":"Agent is offline"}"#)
        await openSheet(model)
        XCTAssertEqual(model.content, .unreachable)

        StubURLProtocol.enqueue(status: 200, body: agentYes)
        StubURLProtocol.enqueue(status: 200, body: try list(enabled: true, candidates: [candidate]))
        model.retry()
        await waitUntil { model.agent == .yes }
        await openSheet(model)

        XCTAssertEqual(model.content, .ready(candidates: [candidate], grants: []))
    }

    func testAnAgentFromBeforeTheConsentIsAskedAgainAndAFailedProbeKeepsWhatIsKnown() async throws {
        let model = makeModel(PreviewTestStack())
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 200, body: agentBeforeConsent)
        StubURLProtocol.enqueue(status: 200, body: try list(enabled: false, reason: "strict_mode"))
        await openSheet(model)
        XCTAssertEqual(model.content, .strict(canAllow: false))

        StubURLProtocol.enqueue(status: 502, body: #"{"detail":"Agent is offline"}"#)
        await model.refresh()
        XCTAssertEqual(model.content, .strict(canAllow: false))

        // The user updated the agent and came back to the screen.
        StubURLProtocol.enqueue(status: 200, body: agentYes)
        await model.refresh()
        XCTAssertEqual(model.content, .strict(canAllow: true))
    }

    func testOpenPreviewsFollowPreviewsChanged() async throws {
        let stack = PreviewTestStack()
        let connection = try await stack.connectedEvents()
        let model = makeModel(stack)
        let first = PreviewTestStack.grant("g1", port: 5173)
        let second = PreviewTestStack.grant("g2", port: 3000)
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 200, body: agentYes)
        StubURLProtocol.enqueue(status: 200, body: try list(enabled: true, candidates: [candidate], grants: [first]))
        await openSheet(model)
        XCTAssertEqual(model.content, .ready(candidates: [candidate], grants: [first]))

        // Another device stopped the first preview and opened a second one.
        let changed = PreviewsChangedPayload(enabled: true, reason: nil, grants: [second])
        connection.emit(.text(try PreviewTestStack.changedEnvelope(changed)))
        await waitUntil { model.content == .ready(candidates: [candidate], grants: [second]) }
        XCTAssertEqual(model.content, .ready(candidates: [candidate], grants: [second]))

        let off = PreviewsChangedPayload(enabled: false, reason: "previews_off", grants: [])
        connection.emit(.text(try PreviewTestStack.changedEnvelope(off)))
        await waitUntil { model.content == .off }
        XCTAssertEqual(model.content, .off)
    }

    func testTheMenuNeedsTheRelayAndChatLinksAlsoNeedTheAgentAndNoStrictReason() async throws {
        let link = URL(string: "http://localhost:5173/path?x=1")!
        let strict = try list(enabled: false, reason: "strict_mode")
        let cases: [(name: String, relay: String, agent: String?, list: String?, menu: Bool, links: Bool)] = [
            ("relay without previews", relayNo, nil, nil, false, false),
            ("older agent", relayYes, agentNo, nil, true, false),
            ("strict mode without the consent", relayYes, agentYes, strict, true, false),
            ("previews on", relayYes, agentYes, try list(enabled: true), true, true),
            ("no list yet", relayYes, agentYes, nil, true, true),
        ]
        for testCase in cases {
            StubURLProtocol.reset()
            StubURLProtocol.enqueue(status: 200, body: testCase.relay)
            if let agent = testCase.agent { StubURLProtocol.enqueue(status: 200, body: agent) }
            let stack = PreviewTestStack()
            let model = makeModel(stack)

            await model.refresh()
            if let body = testCase.list {
                StubURLProtocol.enqueue(status: 200, body: body)
                try await stack.repository.list(sessionId: "s1")
            }

            XCTAssertEqual(model.menuVisible, testCase.menu, testCase.name)
            XCTAssertEqual(model.linksOffered, testCase.links, testCase.name)
            XCTAssertEqual(model.handle(link), testCase.links, testCase.name)
            XCTAssertFalse(model.handle(URL(string: "https://example.com/")!), testCase.name)
            XCTAssertEqual(model.link?.link, testCase.links ? PreviewLink(port: 5173, path: "/path?x=1") : nil, testCase.name)
        }
    }

    func testABadPortAsksNothingAndAClosedSheetForgetsItsErrors() async throws {
        let model = makeModel(PreviewTestStack())
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 200, body: agentYes)
        await model.refresh()
        model.sheetOpen = true
        let asked = StubURLProtocol.requests.count

        for text in ["1023", "abc"] {
            model.openTypedPort(text)
            XCTAssertEqual(model.portError, PreviewCopy.portOutOfRange, text)
        }
        XCTAssertEqual(StubURLProtocol.requests.count, asked, "the agent never sees a port out of range")

        StubURLProtocol.enqueue(status: 409, body: #"{"detail":{"code":"no_listener","message":"Nothing on 8080."}}"#)
        model.openTypedPort("8080")
        await waitUntil { model.error != nil }
        XCTAssertEqual(StubURLProtocol.requests.count, asked + 1)
        XCTAssertEqual(
            try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[asked]),
            ["port": 8080, "session_id": "s1"]
        )
        model.openTypedPort("1")
        XCTAssertNotNil(model.error)
        XCTAssertNotNil(model.portError)

        model.closeSheet()

        XCTAssertNil(model.error, "a refusal shown in the sheet must not come back as the screen's alert")
        XCTAssertNil(model.portError)
    }

    func testSecureFirstFollowsTheLastRefusal() async throws {
        let model = makeModel(PreviewTestStack())
        let unencrypted = #"{"detail":{"code":"secure_channel_required","message":"Use the secure channel."}}"#
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 200, body: agentYes)
        await model.refresh()
        model.sheetOpen = true

        StubURLProtocol.enqueue(status: 403, body: unencrypted)
        model.openTypedPort("5173")
        await waitUntil { model.error != nil }
        XCTAssertTrue(model.secureFirst)

        StubURLProtocol.enqueue(status: 409, body: #"{"detail":{"code":"no_listener","message":"Nothing on 5173."}}"#)
        model.openTypedPort("5173")
        await waitUntil { model.error != nil && model.openingPort == nil }
        XCTAssertEqual(model.error, "Nothing listens on port 5173.")
        XCTAssertFalse(model.secureFirst)

        StubURLProtocol.enqueue(status: 403, body: unencrypted)
        StubURLProtocol.enqueue(status: 200, body: try list(enabled: true))
        model.stop(PreviewTestStack.grant("g1", port: 5173))
        await waitUntil { model.stoppingGrant == nil && model.candidates != nil }
        XCTAssertTrue(model.secureFirst)

        model.closeSheet()
        XCTAssertFalse(model.secureFirst)
    }

    func testARefusedStopNamesThePortUnlessThePreviewIsClosedAlready() async throws {
        let model = makeModel(PreviewTestStack())
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 200, body: agentYes)
        await model.refresh()
        model.sheetOpen = true
        let cases: [(status: Int, code: String, text: String?)] = [
            (500, "internal", PreviewCopy.stopFailed(5173)),
            (404, "grant_not_found", nil),
        ]

        for (status, code, text) in cases {
            StubURLProtocol.enqueue(status: status, body: #"{"detail":{"code":"\#(code)","message":"No."}}"#)
            StubURLProtocol.enqueue(status: 200, body: try list(enabled: true))
            let asked = StubURLProtocol.requests.count
            model.stop(PreviewTestStack.grant("g1", port: 5173))
            await waitUntil { model.stoppingGrant == nil && StubURLProtocol.requests.count == asked + 2 }

            XCTAssertEqual(model.error, text, code)
        }
    }

    func testAChatLinkOpensItsPathInSafariAndThePollWaitsMeanwhile() async throws {
        let model = makeModel(PreviewTestStack())
        let launch = "https://abc.preview.test/__mobaide/launch?code=c1"
        StubURLProtocol.enqueue(status: 200, body: relayYes)
        StubURLProtocol.enqueue(status: 200, body: agentYes)
        await model.refresh()
        model.sheetOpen = true
        XCTAssertTrue(model.handle(URL(string: "http://localhost:5173/path?x=1")!))
        try StubURLProtocol.enqueue(status: 201, body: PreviewTestStack.json(PreviewTestStack.grant("g1", port: 5173)))
        StubURLProtocol.enqueue(status: 200, body: #"{"url":"\#(launch)","expires_in":60}"#)

        model.openLinkPreview()
        await waitUntil { model.launchPage != nil }

        XCTAssertEqual(model.launchPage?.url.absoluteString, launch)
        XCTAssertNil(model.link, "the choice closes once the preview opens")
        XCTAssertEqual(try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[3]), ["path": "/path?x=1"])

        // Safari covers the sheet: its poll reads nothing until the view closes.
        let asked = StubURLProtocol.requests.count
        let returned = Flag()
        let poll = Task {
            await model.pollWhileOpen()
            returned.value = true
        }
        await waitUntil { returned.value }
        poll.cancel()
        await poll.value
        XCTAssertEqual(StubURLProtocol.requests.count, asked)
    }
}
