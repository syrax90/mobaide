import XCTest
@testable import Mobaide

/// The IDs that come from outside the app must not be able to change the
/// shape of a route, or to name an agent that the decision "secure or
/// plaintext" would not recognise.
final class WireIDTests: XCTestCase {
    func testASessionIDIsOnePathPartThatCannotChangeThePath() {
        for valid in ["0123abcd89ef", "s1", "a.b", "…", String(repeating: "a", count: 255)] {
            XCTAssertTrue(WireID.isValidSessionId(valid), valid)
        }
        let refused = ["", ".", "..", "x/y", "a?b", "a#b", "a\u{0}b", "a\nb", String(repeating: "a", count: 256)]
        for invalid in refused {
            XCTAssertFalse(WireID.isValidSessionId(invalid), invalid)
            XCTAssertThrowsError(try WireID.sessionPathSegment(invalid), invalid)
        }
        XCTAssertEqual(try WireID.sessionPathSegment("a b%"), "a%20b%25")
    }

    func testAnAgentIDAndAUserIDAreShortNamesOfLettersDigitsUnderscoreAndHyphen() {
        for valid in ["a", "Agent_1-x", "0f8fad5bd9cb", String(repeating: "a", count: 64)] {
            XCTAssertTrue(WireID.isValidAgentId(valid), valid)
            XCTAssertTrue(WireID.isValidUserId(valid), valid)
        }
        for invalid in ["", "a/b", "a b", "a.b", "..", "é", "a%2Fb", String(repeating: "a", count: 65)] {
            XCTAssertFalse(WireID.isValidAgentId(invalid), invalid)
            XCTAssertFalse(WireID.isValidUserId(invalid), invalid)
        }
    }

    func testAVersion2CodeWithAnAgentIDThatIsNotValidIsNoCode() {
        let key = String(repeating: "a1", count: 32)
        let secret = String(repeating: "b2", count: 32)
        XCTAssertNotNil(PairingPayload.parseMoba2("MOBA2|r||f|1|\(key)|\(secret)|agent-1"))
        XCTAssertNil(PairingPayload.parseMoba2("MOBA2|r||f|1|\(key)|\(secret)|agent/1"))
        XCTAssertNil(PairingPayload.parse("MOBA2|r||f|1|\(key)|\(secret)|agent 1"))
    }
}
