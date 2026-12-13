import XCTest
@testable import Mobaide

private struct DeviceLinkVectorFile: Decodable {
    let code_encode_cases: [EncodeCase]
    let code_parse_cases: [ParseCase]
    let seal_cases: [SealCase]
    let rejected_sealed: [RejectedCase]

    struct CodeFields: Decodable, Equatable {
        let link_id: String
        let exp_unix: Int64
        let device_key: String
        let link_secret: String
        let device_id: String
        let platform: String
        let device_name: String
        let caps: [String]
    }

    struct EncodeCase: Decodable {
        let name: String
        let link_id: String
        let exp_unix: Int64
        let device_key: String
        let link_secret: String
        let device_id: String
        let platform: String
        let device_name: String
        let caps: [String]
        let expect: String
    }

    struct ParseCase: Decodable {
        let name: String
        let raw: String
        let expect: CodeFields?
    }

    struct Linked: Decodable, Equatable {
        let approved_by: ApprovedBy
        let agents: [Agent]
    }

    struct ApprovedBy: Decodable, Equatable {
        let name: String
        let platform: String
    }

    struct Agent: Decodable, Equatable {
        let agent_id: String
        let agent_key: String
        let order: String
        let ticket: String?
    }

    struct SealCase: Decodable {
        let name: String
        let link_id: String
        let device_key_hex: String
        let link_secret_hex: String
        let nonce_hex: String
        let plaintext_json: String
        let sealed: String
        let expect: Linked
    }

    struct RejectedCase: Decodable {
        let name: String
        let link_id: String
        let device_key_hex: String
        let link_secret_hex: String
        let sealed: String
    }
}

/// The iOS arm of `tests/protocol_fixtures/secure_channel/device_link.json`
/// (PROTOCOL.md "Secure channel device approval"), shared with the agent's
/// Python reference, Android and web.
final class DeviceLinkFixtureTests: XCTestCase {
    private func load() throws -> DeviceLinkVectorFile {
        try FixtureLoader.load(DeviceLinkVectorFile.self, path: "secure_channel/device_link.json")
    }

    private func bytes(_ hex: String) throws -> Data {
        try XCTUnwrap(Data(hexString: hex), "not a hex string")
    }

    private func fields(of code: ApprovalCode) -> DeviceLinkVectorFile.CodeFields {
        DeviceLinkVectorFile.CodeFields(
            link_id: code.linkId,
            exp_unix: code.expUnix,
            device_key: code.deviceKey,
            link_secret: code.linkSecret,
            device_id: code.deviceId,
            platform: code.platform,
            device_name: code.name,
            caps: code.caps
        )
    }

    private func json(of linked: LinkedAgents) -> DeviceLinkVectorFile.Linked {
        DeviceLinkVectorFile.Linked(
            approved_by: .init(name: linked.approvedByName, platform: linked.approvedByPlatform),
            agents: linked.agents.map {
                .init(agent_id: $0.agentId, agent_key: $0.agentKey, order: $0.order.rawValue, ticket: $0.ticket)
            }
        )
    }

    func testApprovalCodesEncodeToTheVectorText() throws {
        let file = try load()
        XCTAssertFalse(file.code_encode_cases.isEmpty)

        for entry in file.code_encode_cases {
            let code = ApprovalCode(
                linkId: entry.link_id,
                expUnix: entry.exp_unix,
                deviceKey: entry.device_key,
                linkSecret: entry.link_secret,
                deviceId: entry.device_id,
                platform: entry.platform,
                name: entry.device_name,
                caps: entry.caps
            )
            XCTAssertEqual(try code.encoded(), entry.expect, entry.name)
        }
    }

    func testApprovalCodesParseToTheVectorFieldsOrAreRefused() throws {
        let file = try load()
        XCTAssertTrue(file.code_parse_cases.contains { $0.expect == nil }, "no case to refuse")

        for entry in file.code_parse_cases {
            XCTAssertEqual(ApprovalCode.parse(entry.raw).map(fields(of:)), entry.expect, entry.name)
        }
    }

    func testSealCasesSealToTheVectorValueAndOpenBack() throws {
        let file = try load()
        XCTAssertFalse(file.seal_cases.isEmpty)

        for entry in file.seal_cases {
            let secret = try bytes(entry.link_secret_hex)
            let deviceKey = try bytes(entry.device_key_hex)
            let sealed = try DeviceLink.seal(
                Data(entry.plaintext_json.utf8),
                secret: secret,
                linkId: entry.link_id,
                deviceKey: deviceKey,
                nonce: try bytes(entry.nonce_hex)
            )
            let opened = try DeviceLink.open(entry.sealed, secret: secret, linkId: entry.link_id, deviceKey: deviceKey)

            XCTAssertEqual(sealed, entry.sealed, entry.name)
            XCTAssertEqual(json(of: opened), entry.expect, entry.name)
        }
    }

    func testRejectedSealedValuesAreRefusedAsAWhole() throws {
        let file = try load()
        XCTAssertFalse(file.rejected_sealed.isEmpty)

        for entry in file.rejected_sealed {
            let secret = try bytes(entry.link_secret_hex)
            let deviceKey = try bytes(entry.device_key_hex)
            XCTAssertThrowsError(
                try DeviceLink.open(entry.sealed, secret: secret, linkId: entry.link_id, deviceKey: deviceKey),
                entry.name
            ) { error in
                XCTAssertTrue(error is DeviceLinkError, "\(entry.name): \(error)")
            }
        }
    }
}
