import CryptoKit
import XCTest
@testable import Mobaide

private struct ApprovalTicketVectorFile: Decodable {
    let ticket_keys: [KeyCase]
    let tickets: [TicketCase]

    struct KeyCase: Decodable {
        let name: String
        let private_key_hex: String
        let public_key_hex: String
        let shared_secret_hex: String
        let ticket_key_hex: String
    }

    struct TicketCase: Decodable {
        let name: String
        let agent_id: String
        let approver_private_hex: String
        let approver_public_hex: String
        let agent_public_hex: String
        let device_key_hex: String
        let platform: String
        let device_id: String
        let ordered_at: Int64
        let nonce_hex: String
        let associated_data_hex: String
        let plaintext_json: String
        let ticket: String
        let open_request: [String: String]
    }
}

/// The iOS arm of `tests/protocol_fixtures/secure_channel/approval_ticket.json`
/// (PROTOCOL.md "Secure channel approval ticket"), shared with the agent's
/// Python reference, Android and web. Only the agent opens a ticket, so the
/// list `agent_cases` has no arm here.
final class ApprovalTicketFixtureTests: XCTestCase {
    private func load() throws -> ApprovalTicketVectorFile {
        try FixtureLoader.load(ApprovalTicketVectorFile.self, path: "secure_channel/approval_ticket.json")
    }

    private func bytes(_ hex: String) throws -> Data {
        try XCTUnwrap(Data(hexString: hex), "not a hex string")
    }

    func testTicketKeysComeFromTheKeyAgreementOfTheVectorKeys() throws {
        let file = try load()
        XCTAssertFalse(file.ticket_keys.isEmpty)

        for entry in file.ticket_keys {
            let privateKey = try X25519KeyPair(privateKey: try bytes(entry.private_key_hex))
            let publicKey = try bytes(entry.public_key_hex)
            let key = try ApprovalTicket.key(privateKey: privateKey, publicKey: publicKey)

            XCTAssertEqual(try privateKey.agree(with: publicKey).hexString, entry.shared_secret_hex, entry.name)
            XCTAssertEqual(key.withUnsafeBytes { Data($0) }.hexString, entry.ticket_key_hex, entry.name)
        }
    }

    func testTicketsAreMadeAsTheVectorTicketAndGoIntoTheOpenRequest() throws {
        let file = try load()
        XCTAssertFalse(file.tickets.isEmpty)

        for entry in file.tickets {
            let approverKey = try X25519KeyPair(privateKey: try bytes(entry.approver_private_hex))
            let agentKey = try bytes(entry.agent_public_hex)
            let deviceKey = try bytes(entry.device_key_hex)
            let ticket = try ApprovalTicket.make(
                approverKey: approverKey,
                agentKey: agentKey,
                agentId: entry.agent_id,
                deviceKey: deviceKey,
                platform: entry.platform,
                deviceId: entry.device_id,
                orderedAt: entry.ordered_at,
                nonce: try bytes(entry.nonce_hex)
            )
            let associatedData = try ApprovalTicket.associatedData(
                agentId: entry.agent_id, approverKey: approverKey.publicKey, deviceKey: deviceKey
            )
            let plaintext = try ApprovalTicket.plaintext(
                platform: entry.platform, deviceId: entry.device_id, orderedAt: entry.ordered_at
            )
            var parameters = SecureConnectionParameters(
                agentId: entry.agent_id,
                purpose: .requests,
                deviceKey: X25519KeyPair(),
                agentKey: agentKey,
                deviceId: entry.device_id,
                deviceName: "iPhone"
            )
            parameters.approvalTicket = ticket

            XCTAssertEqual(approverKey.publicKey.hexString, entry.approver_public_hex, entry.name)
            XCTAssertEqual(associatedData.hexString, entry.associated_data_hex, entry.name)
            XCTAssertEqual(String(decoding: plaintext, as: UTF8.self), entry.plaintext_json, entry.name)
            XCTAssertEqual(ticket, entry.ticket, entry.name)
            XCTAssertTrue(DeviceLink.isTicketText(ticket), entry.name)
            XCTAssertEqual(parameters.openRequest, entry.open_request, entry.name)
        }
    }
}
