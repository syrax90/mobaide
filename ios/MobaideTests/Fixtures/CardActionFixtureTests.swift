import XCTest
@testable import Mobaide

private struct CardActionsFixtureFile: Decodable {
    let cases: [ActionCase]

    struct ActionCase: Decodable {
        let name: String
        let card: JSONValue
        let values: [String: JSONValue]
        let button: String
        let text: String
    }
}

/// The iOS arm of `cards/actions.json`: the prompt text a tap on a card's
/// Button sends, built by `ChatCard.actionMessage`, as the web and Android
/// clients build it from the same file.
final class CardActionFixtureTests: XCTestCase {
    private func loadFile() throws -> CardActionsFixtureFile {
        try FixtureLoader.load(CardActionsFixtureFile.self, path: "cards/actions.json")
    }

    /// What the card view keeps for an input the user changed.
    private func inputValue(_ json: JSONValue) -> ChatCardValue? {
        switch json {
        case .bool(let flag): return .flag(flag)
        case .string(let text): return .text(text)
        case .array(let values): return .choices(values.compactMap(\.stringValue))
        case .int(let number): return .number(number)
        default: return nil
        }
    }

    func testEveryGoldenActionMessage() throws {
        let file = try loadFile()
        XCTAssertFalse(file.cases.isEmpty)
        for actionCase in file.cases {
            let card = try XCTUnwrap(ChatCard(json: actionCase.card), "\(actionCase.name): the card is not drawn")

            let text = card.actionMessage(buttonId: actionCase.button, values: actionCase.values.compactMapValues(inputValue))

            XCTAssertEqual(text, actionCase.text, actionCase.name)
        }
    }

    func testAnIdThatNamesNoDrawnButtonSendsNothing() throws {
        let file = try loadFile()
        let first = try XCTUnwrap(file.cases.first)
        let card = try XCTUnwrap(ChatCard(json: first.card))

        XCTAssertNil(card.actionMessage(buttonId: "head", values: [:]))
        XCTAssertNil(card.actionMessage(buttonId: "missing", values: [:]))
    }
}
