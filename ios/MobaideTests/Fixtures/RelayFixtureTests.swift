import XCTest
@testable import Mobaide

private struct RelayFixtureFile: Decodable {
    let url_cases: [URLCase]
    let rest_base_cases: [RESTBaseCase]

    struct URLCase: Decodable {
        let name: String
        let base: String
        let path: String
        let token: String
        let expect: String
    }

    struct RESTBaseCase: Decodable {
        let name: String
        let relay_url: String
        let agent_id: String
        let expect: String
    }
}

final class RelayFixtureTests: XCTestCase {
    private func loadFile() throws -> RelayFixtureFile {
        try FixtureLoader.load(RelayFixtureFile.self, path: "relay/relay_mapping.json")
    }

    func testWebSocketURLTable() throws {
        let file = try loadFile()
        XCTAssertFalse(file.url_cases.isEmpty)
        for urlCase in file.url_cases {
            let url = RelayRouting.webSocketURLString(
                relayServerURL: urlCase.base,
                path: urlCase.path,
                token: urlCase.token
            )
            XCTAssertEqual(url, urlCase.expect, urlCase.name)
        }
    }

    func testAgentRESTBaseTable() throws {
        let file = try loadFile()
        XCTAssertFalse(file.rest_base_cases.isEmpty)
        for baseCase in file.rest_base_cases {
            let base = RelayRouting.agentRESTBaseURL(
                relayServerURL: baseCase.relay_url,
                agentId: baseCase.agent_id
            )
            XCTAssertEqual(base, baseCase.expect, baseCase.name)
        }
    }
}
