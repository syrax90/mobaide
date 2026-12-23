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

    func testAComposedWordStaysWholeAndTheCharacterItEndsInTakesTheLastPlace() throws {
        try inEachInput("abyz1", caret: 2) { input in
            for letters in ["n", "ni", "nih"] {
                input.compose(letters.suffix(1))

                XCTAssertEqual(input.shown, "ab\(letters)yz1", "an input method needs its whole word")
                XCTAssertTrue(input.isComposing)
                XCTAssertEqual(input.value, "abnyz1", "a tap on Send during a composition stays in the limit")
            }

            input.commit("你")

            XCTAssertEqual(input.shown, "ab你yz1")
            XCTAssertEqual(input.value, "ab你yz1")
        }
    }

    func testAComposedWordThatIsTooLongLosesItsEndAndTheTextAfterItStays() throws {
        try inEachInput("abyz1", caret: 2) { input in
            input.compose("nihao")
            input.commit("你好")

            XCTAssertEqual(input.shown, "ab你yz1")
            XCTAssertEqual(input.value, "ab你yz1")
            XCTAssertEqual(input.caret, 3)
        }
        // A tap elsewhere in the field moves the caret, then ends the composition.
        try inEachInput("abyz1", caret: 2) { input in
            input.compose("nihao")
            input.caret = 0
            input.view.unmarkText()
            input.settle()

            XCTAssertEqual(input.shown, "abnyz1")
            XCTAssertEqual(input.value, "abnyz1")
            XCTAssertEqual(input.caret, 0)
        }
        // A word that begins like the text after it, put in as a whole.
        try inEachInput("ab你z1", caret: 2) { input in
            input.mark("你好")
            input.view.unmarkText()
            input.settle()

            XCTAssertEqual(input.shown, "ab你你z1")
            XCTAssertEqual(input.value, "ab你你z1")
            XCTAssertEqual(input.caret, 3)
        }
    }

    func testTheFieldAndItsValueAreCutWhenEditingEndsDuringAComposition() throws {
        try inEachInput("abyz1", caret: 2) { input in
            input.compose("nih")
            input.view.resignFirstResponder()
            input.settle()

            XCTAssertEqual(input.value, "abnyz1")
            XCTAssertEqual(input.shown, "abnyz1")
        }
    }

    /// Runs the body on the one-line field and on the text area, each in a
    /// window as a card shows it, with the focus and a limit of 6.
    private func inEachInput(_ start: String, caret: Int, _ body: (HostedInput) throws -> Void) throws {
        for lines in [false, true] {
            let input = try HostedInput(start, lines: lines)
            input.caret = caret
            try XCTContext.runActivity(named: lines ? "text area" : "one-line field") { _ in try body(input) }
        }
    }
}

/// A text input of a card with its SwiftUI wrapper. It gets each step that the
/// system's Pinyin keyboard was seen to make: that keyboard asks the delegate
/// about every letter and every commit, and a commit marks the word before it
/// ends the composition.
@MainActor
private final class HostedInput {
    private final class Model: ObservableObject {
        @Published var text: String
        init(_ text: String) { self.text = text }
    }

    private struct Host: View {
        @ObservedObject var model: Model
        let lines: Bool

        var body: some View {
            let config = ChatCardFieldConfig(
                label: "Note", hint: nil, limit: 6, enabled: true, textColor: .black, placeholderColor: .gray
            )
            if lines {
                ChatCardTextArea(text: $model.text, focused: .constant(true), config: config)
            } else {
                ChatCardTextField(text: $model.text, focused: .constant(true), config: config)
            }
        }
    }

    let view: UIView & UITextInput
    private let model: Model
    private let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))

    init(_ start: String, lines: Bool) throws {
        model = Model(start)
        window.rootViewController = UIHostingController(rootView: Host(model: model, lines: lines))
        window.makeKeyAndVisible()
        window.layoutIfNeeded()
        func find(in view: UIView) -> (UIView & UITextInput)? {
            if view is ChatCardUITextField || view is ChatCardUITextView { return view as? UIView & UITextInput }
            return view.subviews.lazy.compactMap(find).first
        }
        view = try XCTUnwrap(find(in: window))
        XCTAssertTrue(view.becomeFirstResponder())
    }

    var value: String { model.text }
    var shown: String { (view as? UITextField)?.text ?? (view as? UITextView)?.text ?? "" }
    var isComposing: Bool { view.markedTextRange != nil }

    var caret: Int {
        get { view.selectedTextRange.map { view.offset(from: view.beginningOfDocument, to: $0.end) } ?? -1 }
        set {
            guard let place = view.position(from: view.beginningOfDocument, offset: newValue) else { return }
            view.selectedTextRange = view.textRange(from: place, to: place)
        }
    }

    func compose(_ letters: some StringProtocol) {
        for letter in letters.map(String.init) where asks(letter, in: NSRange(location: caret, length: 0)) {
            mark((view.markedTextRange.flatMap(view.text(in:)) ?? "") + letter)
        }
        settle()
    }

    func commit(_ word: String) {
        guard let marked = view.markedTextRange else { return XCTFail("nothing is composed") }
        let range = NSRange(
            location: view.offset(from: view.beginningOfDocument, to: marked.start),
            length: view.offset(from: marked.start, to: marked.end)
        )
        guard asks(word, in: range) else { return }
        mark(word)
        view.unmarkText()
        settle()
    }

    private func asks(_ text: String, in range: NSRange) -> Bool {
        if let field = view as? UITextField {
            return field.delegate?.textField?(field, shouldChangeCharactersIn: range, replacementString: text) ?? true
        }
        guard let area = view as? UITextView else { return true }
        return area.delegate?.textView?(area, shouldChangeTextIn: range, replacementText: text) ?? true
    }

    func mark(_ text: String) {
        view.setMarkedText(text, selectedRange: NSRange(location: text.utf16.count, length: 0))
    }

    /// Lets SwiftUI give the changed value back to the input.
    func settle() {
        RunLoop.main.run(mode: .default, before: Date())
        window.layoutIfNeeded()
    }
}
