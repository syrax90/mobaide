import XCTest
@testable import Mobaide

final class RelayRoutingTests: XCTestCase {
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

    func testTrailingSlashRelayURLDoesNotDoubleSlashRESTBase() {
        XCTAssertEqual(
            RelayRouting.agentRESTBaseURL(
                relayServerURL: "https://relay.example.com//",
                agentId: "A1"
            ),
            "https://relay.example.com/proxy/A1"
        )
    }

    // MARK: - Secure channel routes

    private func route(_ string: String) throws -> RelayRouting.WebSocketRoute {
        RelayRouting.webSocketRoute(of: try XCTUnwrap(URL(string: string)))
    }

    private func agentURL(
        _ purpose: SecureChannelWire.Purpose, agentId: String = "A1", sessionId: String = "",
        relay: String = "https://relay.test", token: String = "tok"
    ) -> String? {
        RelayRouting.agentWebSocketURLString(
            relayServerURL: relay,
            channel: .init(agentId: agentId, purpose: purpose, sessionId: sessionId),
            token: token
        )
    }

    /// Every URL that this app builds for an agent is a secure route, with the
    /// token as it is, and the reader finds the same channel in it.
    func testEachAgentChannelGetsItsSecureRouteAndIsReadBack() throws {
        let expected: [(purpose: SecureChannelWire.Purpose, sessionId: String, url: String)] = [
            (.sessionIO, "s-1", "wss://relay.test/prefix/relay/ws/secure/A1/session_io?token=ab+c/d=&session_id=s-1"),
            (.sessionsList, "", "wss://relay.test/prefix/relay/ws/secure/A1/sessions_list?token=ab+c/d="),
            (.events, "", "wss://relay.test/prefix/relay/ws/secure/A1/events?token=ab+c/d="),
            (.autoscan, "", "wss://relay.test/prefix/relay/ws/secure/A1/autoscan?token=ab+c/d="),
            (.requests, "", "wss://relay.test/prefix/relay/ws/secure/A1/requests?token=ab+c/d="),
        ]
        for (purpose, sessionId, url) in expected {
            let built = try XCTUnwrap(
                agentURL(purpose, sessionId: sessionId, relay: "https://relay.test/prefix/", token: "ab+c/d=")
            )
            XCTAssertEqual(built, url)
            XCTAssertEqual(
                try route(built), .agent(.init(agentId: "A1", purpose: purpose, sessionId: sessionId)), url
            )
        }
        XCTAssertEqual(try route("wss://relay.test/ws/user-events?token=t"), .relayOwn)
    }

    func testNoRouteIsBuiltForIDsThatAreNotValid() {
        XCTAssertNil(agentURL(.events, agentId: "a/b"))
        XCTAssertNil(agentURL(.requests, agentId: "a/b"))
        XCTAssertNil(agentURL(.events, sessionId: "s-1"))
        XCTAssertNil(agentURL(.sessionIO))
        XCTAssertNil(agentURL(.sessionIO, sessionId: "s/1"))
    }

    /// A URL that is not exactly a known shape opens nothing. The plaintext
    /// routes of an agent are no known shape either.
    func testAURLThatIsNotAKnownShapeIsMalformed() throws {
        let malformed = [
            "wss://relay.test/relay/ws/session/A1/s-1?token=t",
            "wss://relay.test/relay/ws/events/A1?token=t",
            "wss://relay.test/relay/ws/sessions/A1?token=t",
            "wss://relay.test/relay/ws/autoscan/A1?token=t",
            "wss://relay.test/ws/events?token=t",
            "wss://relay.test/relay/ws/secure/bad%2Fid/events",
            "wss://relay.test/relay/ws/secure/bad%20id/events",
            "wss://relay.test/relay/ws/secure/A1/terminal",
            "wss://relay.test/relay/ws/secure/A1/session_io?session_id=s%2F1",
            "wss://relay.test/relay/ws/secure/A1/session_io?session_id=s-1&session_id=s-2",
            "wss://relay.test/relay/ws/secure/A1/session_io",
            "wss://relay.test/relay/ws/secure/A1/events?session_id=s-1",
            "wss://relay.test/relay/ws/secure//events",
            "wss://relay.test/relay/ws/secure/A1",
            "wss://relay.test/relay/ws/user-events",
            "wss://relay.test/ws/other",
            "wss://relay.test/",
        ]
        for string in malformed {
            XCTAssertEqual(try route(string), .malformed, string)
        }
    }

    func testAnAgentAPICallIsReadFromItsInternalAddress() {
        let address = RelayRouting.AgentAddress(relayServerURL: "https://relay.test/", agentId: "A1")
        let expected = RelayRouting.ProxyTarget(
            relayServerURL: "https://relay.test",
            agentId: "A1",
            path: "/api/sessions/a b",
            query: ["dry": "1"]
        )
        let call = "https://relay.test/proxy/A1/api/sessions/a%20b?dry=1"

        XCTAssertEqual(RelayRouting.proxyTarget(of: call, for: address), expected)
    }

    /// The agent gets the decoded path. A part that decodes to a "/" or holds a
    /// control character would be another path there, so the call has no
    /// target and nothing is sent.
    func testAPathPartThatHidesASlashOrAControlCharacterHasNoTarget() {
        let address = RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: "A1")
        for path in ["/api/projects/a%2Fb", "/api/sessions/s1%2F..%2Fx/git/status", "/api/projects/a%0Ab", "/api/x%00"] {
            let call = "https://relay.test/proxy/A1" + path
            XCTAssertNil(RelayRouting.proxyTarget(of: call, for: address), path)
        }
        XCTAssertEqual(
            RelayRouting.proxyTarget(of: "https://relay.test/proxy/A1/api/projects/a%20b%3Fc", for: address)?.path,
            "/api/projects/a b?c"
        )
    }

    func testACallThatIsNotExactlyToTheAgentsAddressHasNoTarget() {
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
            "https://relay.test/proxy/a%2Fb/api/sessions",
            "https://relay.test/proxy/A1",
            "https://relay.test/api/agents",
        ] {
            XCTAssertNil(RelayRouting.proxyTarget(of: string, for: address), string)
        }
    }
}
