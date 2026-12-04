import XCTest
@testable import Mobaide

private struct PairingFixtureFile: Decodable {
    let parse_cases: [ParseCase]

    struct ParseCase: Decodable {
        let name: String
        let raw: String
        let expect: Expectation?
    }

    struct Expectation: Decodable {
        let version: String
        let relay_url: String
        let nonce: String
        let trust_key_fp: String
        let exp_unix: Int64
    }
}

/// The iOS arm of `tests/protocol_fixtures/pairing/qr_payload.json`.
///
/// `PairingPayloadTests` covers the same parser against hand-written cases;
/// this drives the table the agent, Android and the web client all read, so a
/// tightening on one platform cannot land without the others following.
/// Encoding and the pairing link are agent-and-web only — iOS never produces a
/// payload — so `encode_cases` and `link_cases` are deliberately not run here.
final class PairingFixtureTests: XCTestCase {
    private func loadFile() throws -> PairingFixtureFile {
        try FixtureLoader.load(PairingFixtureFile.self, path: "pairing/qr_payload.json")
    }

    func testParseTable() throws {
        let file = try loadFile()
        XCTAssertFalse(file.parse_cases.isEmpty)
        for parseCase in file.parse_cases {
            let parsed = PairingPayload.parseMoba1(parseCase.raw)
            guard let expected = parseCase.expect else {
                XCTAssertNil(parsed, parseCase.name)
                continue
            }
            XCTAssertEqual(
                parsed,
                ParsedQrPairingPayload(
                    version: expected.version,
                    relayUrl: expected.relay_url,
                    nonce: expected.nonce,
                    trustKeyFp: expected.trust_key_fp,
                    expUnix: expected.exp_unix
                ),
                parseCase.name
            )
        }
    }

    /// The golden is only worth having if it carries the rejections; a table
    /// of happy paths would pass against a parser that accepted everything.
    func testTableCoversBothOutcomes() throws {
        let file = try loadFile()
        XCTAssertGreaterThanOrEqual(file.parse_cases.filter { $0.expect != nil }.count, 3)
        XCTAssertGreaterThanOrEqual(file.parse_cases.filter { $0.expect == nil }.count, 10)
    }
}

private struct PairingV2FixtureFile: Decodable {
    let parse_cases: [ParseCase]
    let link_cases: [LinkCase]

    struct ParseCase: Decodable {
        let name: String
        let raw: String
        let expect: Expectation?
    }

    struct Expectation: Decodable {
        let relay_url: String
        let nonce: String
        let trust_key_fp: String
        let exp_unix: Int64
        let agent_key: String
        let pairing_secret: String
        let agent_id: String
    }

    struct LinkCase: Decodable {
        let name: String
        let payload: String
        let expect: String
    }
}

/// The iOS arm of `tests/protocol_fixtures/pairing/qr_payload_v2.json`: the
/// `MOBA2` parse table and the pairing link that carries a code. iOS never
/// produces a code, so `encode_cases` is not run here.
final class PairingV2FixtureTests: XCTestCase {
    private func loadFile() throws -> PairingV2FixtureFile {
        try FixtureLoader.load(PairingV2FixtureFile.self, path: "pairing/qr_payload_v2.json")
    }

    func testParseTable() throws {
        let file = try loadFile()
        XCTAssertGreaterThanOrEqual(file.parse_cases.filter { $0.expect != nil }.count, 3)
        XCTAssertGreaterThanOrEqual(file.parse_cases.filter { $0.expect == nil }.count, 10)
        for parseCase in file.parse_cases {
            let parsed = PairingPayload.parseMoba2(parseCase.raw)
            guard let expected = parseCase.expect else {
                XCTAssertNil(parsed, parseCase.name)
                continue
            }
            let code = ParsedPairingCodeV2(
                relayUrl: expected.relay_url,
                nonce: expected.nonce,
                trustKeyFp: expected.trust_key_fp,
                expUnix: expected.exp_unix,
                agentKey: expected.agent_key,
                pairingSecret: expected.pairing_secret,
                agentId: expected.agent_id
            )
            XCTAssertEqual(parsed, code, parseCase.name)
            XCTAssertEqual(PairingPayload.parse(parseCase.raw), .version2(code), parseCase.name)
            XCTAssertEqual(code.isEnrolmentCode, expected.nonce.isEmpty, parseCase.name)
            XCTAssertEqual(code.agentKeyBytes.count, 32, parseCase.name)
            XCTAssertEqual(code.agentKeyBytes.map { String(format: "%02x", $0) }.joined(), expected.agent_key)
        }
    }

    func testAPairingLinkIsReadLikeTheCodeItCarries() throws {
        let file = try loadFile()
        XCTAssertFalse(file.link_cases.isEmpty)
        for linkCase in file.link_cases {
            let code = try XCTUnwrap(PairingPayload.parseMoba2(linkCase.payload), linkCase.name)
            XCTAssertEqual(PairingPayload.parse(linkCase.expect), .version2(code), linkCase.name)
        }
    }

    func testALinkThatCarriesNoCodeIsRefused() {
        XCTAssertNil(PairingPayload.parse("https://app.mobaide.com/pair#"))
        XCTAssertNil(PairingPayload.parse("https://app.mobaide.com/pair#not base64!"))
        // Valid base64url of a text that is not a pairing code.
        XCTAssertNil(PairingPayload.parse("https://app.mobaide.com/pair#aGVsbG8"))
        // A code after another path is not a pairing link.
        XCTAssertNil(PairingPayload.parse("https://app.mobaide.com/other#TU9CQTF8cnxufGZ8MTAw"))
    }

    func testAVersion1CodeStillParsesAsVersion1() {
        guard case .version1(let payload) = PairingPayload.parse("MOBA1|https://relay.test|nonce-abc|ff|100") else {
            return XCTFail("a MOBA1 text must parse as version 1")
        }
        XCTAssertEqual(payload.nonce, "nonce-abc")
    }

    func testTheTextOfAParsedCodeHoldsNoSecret() throws {
        let file = try loadFile()
        let raw = try XCTUnwrap(file.parse_cases.first { $0.expect != nil }).raw
        let code = try XCTUnwrap(PairingPayload.parseMoba2(raw))

        for text in ["\(code)", String(describing: code), String(reflecting: code)] {
            XCTAssertFalse(text.contains(code.pairingSecret))
            XCTAssertFalse(text.contains(code.agentKey))
        }
    }
}
