import XCTest
@testable import Mobaide

final class RelayRoutingTests: XCTestCase {
    func testKnownChannelRewrites() {
        XCTAssertEqual(RelayRouting.mapToRelayPath("ws/events", agentId: "A1"), "relay/ws/events/A1")
        XCTAssertEqual(RelayRouting.mapToRelayPath("ws/sessions", agentId: "A1"), "relay/ws/sessions/A1")
        XCTAssertEqual(RelayRouting.mapToRelayPath("ws/autoscan", agentId: "A1"), "relay/ws/autoscan/A1")
    }

    func testFallbackRewriteWrapsUnknownPaths() {
        XCTAssertEqual(
            RelayRouting.mapToRelayPath("ws/other/x", agentId: "A1"),
            "relay/ws/other/x/A1"
        )
    }

    func testRelayHostedChannelUsesWsForHTTPBase() {
        let url = RelayRouting.webSocketURLString(
            relayServerURL: "http://192.168.1.5:8000",
            path: "ws/user-events",
            token: "t"
        )
        XCTAssertEqual(url, "ws://192.168.1.5:8000/ws/user-events?token=t")
    }

    func testRelayHostedChannelUsesWssForHTTPSBaseAndKeepsThePath() {
        let url = RelayRouting.webSocketURLString(
            relayServerURL: "https://relay.example.com",
            path: "ws/user-events",
            token: "tok"
        )
        XCTAssertEqual(url, "wss://relay.example.com/ws/user-events?token=tok")
    }

    func testAgentChannelRewritesPathAndKeepsRawToken() {
        let url = RelayRouting.agentWebSocketURLString(
            relayServerURL: "https://relay.example.com",
            path: "ws/session/s1",
            agentId: "A1",
            token: "ab+c/d="
        )
        XCTAssertEqual(url, "wss://relay.example.com/relay/ws/session/A1/s1?token=ab+c/d=")
    }

    func testTokenAppendsWithAmpersandWhenQueryPresent() {
        let url = RelayRouting.webSocketURLString(
            relayServerURL: "https://host",
            path: "ws/events?foo=1",
            token: "t"
        )
        XCTAssertEqual(url, "wss://host/ws/events?foo=1&token=t")
    }

    func testAppendQueryItemChainsOntoAnExistingQuery() {
        XCTAssertEqual(
            RelayRouting.appendQueryItem(to: "wss://host/ws/user-events?token=t", name: "device_id", value: "D-1"),
            "wss://host/ws/user-events?token=t&device_id=D-1",
            "the user channel appends its device hint after the token"
        )
    }

    func testTrailingSlashBaseDoesNotDoubleSlashWebSocketURL() {
        let url = RelayRouting.agentWebSocketURLString(
            relayServerURL: "https://relay.example.com/",
            path: "ws/events",
            agentId: "A1",
            token: "t"
        )
        XCTAssertEqual(url, "wss://relay.example.com/relay/ws/events/A1?token=t")
    }

    func testTrailingSlashRelayURLDoesNotDoubleSlashRESTBase() {
        XCTAssertEqual(
            RelayRouting.agentRESTBaseURL(
                relayServerURL: "https://relay.example.com//",
                agentId: "A1"
            ),
            "https://relay.example.com/proxy/A1"
        )
    }

    func testAgentRESTBaseURLRequiresTheRelayAndTheAgentId() {
        XCTAssertNil(
            RelayRouting.agentRESTBaseURL(relayServerURL: "https://relay.example.com", agentId: nil)
        )
        XCTAssertNil(RelayRouting.agentRESTBaseURL(relayServerURL: nil, agentId: "A1"))
    }

    // MARK: - Secure channel routes

    private func route(_ string: String) throws -> RelayRouting.WebSocketRoute {
        RelayRouting.webSocketRoute(of: try XCTUnwrap(URL(string: string)))
    }

    func testEachAgentChannelIsReadWithItsPurpose() throws {
        XCTAssertEqual(
            try route("wss://relay.test/relay/ws/session/A1/s-1?token=t"),
            .agent(.init(agentId: "A1", purpose: .sessionIO, sessionId: "s-1"))
        )
        XCTAssertEqual(try route("wss://relay.test/relay/ws/events/A1"), .agent(.init(agentId: "A1", purpose: .events)))
        XCTAssertEqual(
            try route("wss://relay.test/relay/ws/sessions/A1"),
            .agent(.init(agentId: "A1", purpose: .sessionsList))
        )
        XCTAssertEqual(
            try route("wss://relay.test/prefix/relay/ws/autoscan/A1"),
            .agent(.init(agentId: "A1", purpose: .autoscan))
        )
        XCTAssertEqual(try route("wss://relay.test/ws/user-events?token=t"), .relayOwn)
    }

    /// A URL that is not exactly a known shape opens nothing. It must never
    /// be read as "not an agent", which would be a plaintext connection.
    func testAURLThatIsNotAKnownShapeIsMalformed() throws {
        let malformed = [
            "wss://relay.test/relay/ws/events/bad%2Fid",
            "wss://relay.test/relay/ws/events/bad%20id",
            "wss://relay.test/relay/ws/terminal/A1",
            "wss://relay.test/relay/ws/session/A1/s%2F1",
            "wss://relay.test/relay/ws/session/A1",
            "wss://relay.test/relay/ws//A1",
            "wss://relay.test/relay/ws/user-events",
            "wss://relay.test/ws/other",
            "wss://relay.test/",
        ]
        for string in malformed {
            XCTAssertEqual(try route(string), .malformed, string)
        }
    }

    func testTheSecureRouteKeepsTheHostAndTheTokenOfThePlaintextURL() throws {
        let events = try XCTUnwrap(URL(string: "wss://relay.test/prefix/relay/ws/events/A1?token=tok"))
        let session = try XCTUnwrap(URL(string: "wss://relay.test/relay/ws/session/A1/s-1?token=tok"))

        XCTAssertEqual(
            RelayRouting.secureWebSocketURL(for: .init(agentId: "A1", purpose: .events), replacing: events)?
                .absoluteString,
            "wss://relay.test/prefix/relay/ws/secure/A1/events?token=tok"
        )
        XCTAssertEqual(
            RelayRouting.secureWebSocketURL(
                for: .init(agentId: "A1", purpose: .sessionIO, sessionId: "s-1"), replacing: session
            )?.absoluteString,
            "wss://relay.test/relay/ws/secure/A1/session_io?token=tok&session_id=s-1"
        )
        XCTAssertEqual(
            RelayRouting.secureRequestsURLString(relayServerURL: "https://relay.test/", agentId: "A1", token: "tok"),
            "wss://relay.test/relay/ws/secure/A1/requests?token=tok"
        )
    }

    func testNoSecureRouteIsBuiltForIDsThatAreNotValid() throws {
        let url = try XCTUnwrap(URL(string: "wss://relay.test/relay/ws/events/A1?token=tok"))

        XCTAssertNil(RelayRouting.secureWebSocketURL(for: .init(agentId: "a/b", purpose: .events), replacing: url))
        XCTAssertNil(
            RelayRouting.secureWebSocketURL(for: .init(agentId: "A1", purpose: .events, sessionId: "s-1"), replacing: url)
        )
        XCTAssertNil(RelayRouting.secureWebSocketURL(for: .init(agentId: "A1", purpose: .sessionIO), replacing: url))
        XCTAssertNil(
            RelayRouting.secureWebSocketURL(
                for: .init(agentId: "A1", purpose: .sessionIO, sessionId: "s/1"), replacing: url
            )
        )
        XCTAssertNil(RelayRouting.secureRequestsURLString(relayServerURL: "https://relay.test", agentId: "a/b", token: "t"))
    }

    func testAnAgentAPICallIsReadAsTheProxyRoutePassesItOn() throws {
        let address = RelayRouting.AgentAddress(relayServerURL: "https://relay.test/", agentId: "A1")
        let expected = RelayRouting.ProxyTarget(
            relayServerURL: "https://relay.test",
            agentId: "A1",
            path: "/api/sessions/a b",
            query: ["dry": "1"]
        )
        let call = "https://relay.test/proxy/A1/api/sessions/a%20b?dry=1"

        XCTAssertEqual(RelayRouting.proxyTarget(of: call, for: address), expected)
        XCTAssertEqual(RelayRouting.proxyTarget(of: try XCTUnwrap(URL(string: call))), expected)
    }

    /// The agent gets the decoded path. A part that decodes to a "/" or holds a
    /// control character would be another path there, so the call has no
    /// target and nothing is sent.
    func testAPathPartThatHidesASlashOrAControlCharacterHasNoTarget() throws {
        let address = RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: "A1")
        for path in ["/api/projects/a%2Fb", "/api/sessions/s1%2F..%2Fx/git/status", "/api/projects/a%0Ab", "/api/x%00"] {
            let call = "https://relay.test/proxy/A1" + path
            XCTAssertNil(RelayRouting.proxyTarget(of: call, for: address), path)
            XCTAssertNil(RelayRouting.proxyTarget(of: try XCTUnwrap(URL(string: call))), path)
        }
        XCTAssertEqual(
            RelayRouting.proxyTarget(of: "https://relay.test/proxy/A1/api/projects/a%20b%3Fc", for: address)?.path,
            "/api/projects/a b?c"
        )
    }

    func testACallThatIsNotExactlyTheAgentsProxyRouteHasNoTarget() throws {
        let address = RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: "A1")

        XCTAssertNil(RelayRouting.proxyTarget(of: "https://relay.test/proxy/A2/api/sessions", for: address))
        XCTAssertNil(RelayRouting.proxyTarget(of: "https://relay.test/proxy/A1/other/sessions", for: address))
        XCTAssertNil(RelayRouting.proxyTarget(of: "https://evil.test/proxy/A1/api/sessions", for: address))
        XCTAssertNil(
            RelayRouting.proxyTarget(
                of: "https://relay.test/proxy/a%2Fb/api/sessions",
                for: .init(relayServerURL: "https://relay.test", agentId: "a/b")
            )
        )
        for string in [
            "https://relay.test/proxy/A1/other/sessions",
            "https://relay.test/proxy/a%2Fb/api/sessions",
            "https://relay.test/proxy/A1",
            "https://relay.test/api/agents",
        ] {
            XCTAssertNil(RelayRouting.proxyTarget(of: try XCTUnwrap(URL(string: string))), string)
        }
    }
}
