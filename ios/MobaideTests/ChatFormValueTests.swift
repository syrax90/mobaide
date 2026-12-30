import XCTest
@testable import Mobaide

/// `ChatFormValue.initial` seeds a numeric field from its ACP default. A
/// default beyond Int range decodes as `.double` and once trapped in
/// `String(Int(value))`, crashing the app on a form question.
final class ChatFormValueTests: XCTestCase {

    private func field(type: String, defaultJSON: String) throws -> ChatFormField {
        let json = #"{"key":"n","type":"\#(type)","default":\#(defaultJSON)}"#
        return try WireJSON.decoder().decode(ChatFormField.self, from: Data(json.utf8))
    }

    func testNumericDefaultsSeedTheirTextWithoutTrapping() throws {
        let cases: [(type: String, json: String, text: String)] = [
            ("integer", "9223372036854775808", "9223372036854775808"),
            ("number", "18446744073709551616", "18446744073709551616"),
            ("number", "-1e19", "-10000000000000000000"),
            ("integer", "42", "42"),
            ("number", "2.5", "2.5"),
        ]
        for item in cases {
            let field = try field(type: item.type, defaultJSON: item.json)
            XCTAssertEqual(ChatFormValue.initial(field), .text(item.text), "\(item.type) default \(item.json)")
        }
    }

    func testHugeNumberDefaultSubmitsAsItsOwnValue() throws {
        let field = try field(type: "number", defaultJSON: "1e19")

        let value = ChatFormValue.initial(field)

        XCTAssertEqual(value.wire(for: field), .double(1e19))
        XCTAssertTrue(value.isValid(for: field))
    }
}
