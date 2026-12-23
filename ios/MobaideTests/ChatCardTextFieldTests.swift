import SwiftUI
import UIKit
import XCTest
@testable import Mobaide

/// The text inputs of a card cut what the user types or pastes to the limit
/// of the field, counted in code points as the PC agent counts them.
@MainActor
final class ChatCardTextFieldTests: XCTestCase {
    private var text = ""
    private var binding: Binding<String> {
        Binding(get: { self.text }, set: { self.text = $0 })
    }

    func testAPasteIntoTheFieldIsCutToTheLimitAndTheTextAroundItStays() {
        let coordinator = ChatCardTextField.Coordinator(text: binding, focused: .constant(true), limit: 6)
        let field = UITextField()
        field.text = "ab😀z"

        // After the emoji, which is two UTF-16 units and one character of the limit.
        XCTAssertFalse(coordinator.textField(field, shouldChangeCharactersIn: NSRange(location: 4, length: 0), replacementString: "1234"))

        XCTAssertEqual(field.text, "ab😀12z")
        XCTAssertEqual(text, "ab😀12z")
        XCTAssertFalse(coordinator.textField(field, shouldChangeCharactersIn: NSRange(location: 0, length: 0), replacementString: "x"))
        XCTAssertEqual(field.text, "ab😀12z", "a full field takes nothing more")
        XCTAssertTrue(
            coordinator.textField(field, shouldChangeCharactersIn: NSRange(location: 0, length: 2), replacementString: "xy"),
            "a full field takes a text in place of one as long"
        )
    }

    func testAPasteIntoTheTextAreaKeepsItsLinesAndIsCutToTheLimit() {
        let coordinator = ChatCardTextArea.Coordinator(text: binding, focused: .constant(true), limit: 6)
        let view = UITextView()
        view.text = "ab"

        XCTAssertFalse(coordinator.textView(view, shouldChangeTextIn: NSRange(location: 2, length: 0), replacementText: "\ncd\nef"))

        XCTAssertEqual(view.text, "ab\ncd\n")
        XCTAssertEqual(text, "ab\ncd\n")
    }
}
