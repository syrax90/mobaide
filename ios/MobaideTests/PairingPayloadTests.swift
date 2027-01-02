import XCTest
@testable import Mobaide

final class PairingPayloadTests: XCTestCase {
    func testValidPayload() {
        let parsed = PairingPayload.parseMoba1("MOBA1|https://relay.example.com|nonce-123|fp-abc|1893456000")
        XCTAssertEqual(
            parsed,
            ParsedQrPairingPayload(
                version: "MOBA1",
                relayUrl: "https://relay.example.com",
                nonce: "nonce-123",
                trustKeyFp: "fp-abc",
                expUnix: 1_893_456_000
            )
        )
    }

    func testWrongFieldCountIsMalformed() {
        XCTAssertNil(PairingPayload.parseMoba1("MOBA1|r|n|f"))        // 4 fields
        XCTAssertNil(PairingPayload.parseMoba1("MOBA1|r|n|f|100|x"))  // 6 fields
        XCTAssertNil(PairingPayload.parseMoba1(""))                   // 0/1 fields
    }

    func testUnknownVersionIsMalformed() {
        XCTAssertNil(PairingPayload.parseMoba1("MOBA2|r|n|f|100"))
        XCTAssertNil(PairingPayload.parseMoba1("moba1|r|n|f|100"))
    }

    func testBlankRequiredFieldsAreMalformed() {
        XCTAssertNil(PairingPayload.parseMoba1("MOBA1||n|f|100"))   // blank relay
        XCTAssertNil(PairingPayload.parseMoba1("MOBA1|r||f|100"))   // blank nonce
        XCTAssertNil(PairingPayload.parseMoba1("MOBA1|r|n| |100"))  // whitespace-only fp
    }

    /// The confirm step shows the time that is left in the words of the web client.
    func testTheTimeLeftOfACodeIsInWholeMinutes() {
        let now = Date(timeIntervalSince1970: 1_893_456_000.9)
        let cases: [(secondsLeft: Int64, text: String)] = [
            (-600, "in under a minute"),
            (59, "in under a minute"),
            (60, "in 1 minute"),
            (119, "in 1 minute"),
            (120, "in 2 minutes"),
            (599, "in 9 minutes"),
        ]
        for (secondsLeft, text) in cases {
            XCTAssertEqual(PairingPayload.expiresIn(1_893_456_000 + secondsLeft, now: now), text, "\(secondsLeft) s left")
        }
    }
}
