import XCTest
@testable import Mobaide

/// `previewCapability` gates the Preview menu (relay) and the sheet and chat
/// links (agent); `previewsSettingCapability` gates "Allow previews". Only an
/// explicit `true` counts, so an older agent or relay gets no route that 404s.
final class VersionDtoPreviewCapabilityTests: XCTestCase {
    private func version(_ capabilities: JSONValue) -> VersionInfoResponse {
        VersionInfoResponse(
            name: "mobaide_agent",
            server_version: "0.3.60",
            protocol_versions: [8],
            min_client_version: 6,
            capabilities: capabilities
        )
    }

    func testReadsPreviewFromAnExplicitTrueOnly() {
        let cases: [(capabilities: JSONValue, expected: Bool)] = [
            (["preview": true], true),
            (["preview": false], false),
            (["preview": "true"], false),
            (["preview": 1], false),
            (["agent_settings": .object(["previews": true])], false),
            (.object([:]), false),
            (.null, false),
        ]
        for (capabilities, expected) in cases {
            XCTAssertEqual(version(capabilities).previewCapability, expected, "\(capabilities)")
        }
    }

    func testReadsThePreviewsSwitchFromAgentSettingsOnly() {
        let cases: [(capabilities: JSONValue, expected: Bool)] = [
            (["agent_settings": .object(["previews": true])], true),
            (["agent_settings": .object(["previews": false])], false),
            (["agent_settings": .object(["previews": "true"])], false),
            (["agent_settings": .object(["keep_awake": true])], false),
            (["preview": true], false),
            (.object([:]), false),
        ]
        for (capabilities, expected) in cases {
            XCTAssertEqual(version(capabilities).previewsSettingCapability, expected, "\(capabilities)")
        }
    }

    func testTheVersionFixtureOffersPreviewsOnlyInItsPreviewCases() throws {
        let path = "dto/agent/VersionInfoResponse.json"
        let agent = try FixtureLoader.decodeCase(VersionInfoResponse.self, path: path, name: "preview_capability")
        let relay = try FixtureLoader.decodeCase(VersionInfoResponse.self, path: path, name: "relay_preview_capability")
        let older = try FixtureLoader.decodeCase(VersionInfoResponse.self, path: path, name: "voice_capability")
        let bare = try FixtureLoader.decodeCase(
            VersionInfoResponse.self, path: path, name: "missing_capabilities_defaults_to_empty_object"
        )

        XCTAssertTrue(agent.previewCapability)
        XCTAssertTrue(agent.previewsSettingCapability)
        XCTAssertTrue(relay.previewCapability)
        XCTAssertFalse(older.previewCapability)
        XCTAssertFalse(older.previewsSettingCapability)
        XCTAssertFalse(bare.previewCapability)
    }
}
