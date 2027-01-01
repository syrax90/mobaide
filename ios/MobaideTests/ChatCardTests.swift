import SwiftUI
import XCTest
@testable import Mobaide

/// `ChatCard(json:)` (web `cardModel.test.ts`): the client checks the PC
/// agent's card limits again. A card-level failure gives no card, so the tool
/// row keeps its text version; a bad component is left out with the blocks
/// under it, and a bad child reference leaves out only that child.
final class ChatCardTests: XCTestCase {
    private struct ChatFramesFile: Decodable {
        let server: [ServerCase]

        struct ServerCase: Decodable {
            let name: String
            let frame: JSONValue
        }
    }

    /// A card as its top-level fields and its components, so a case can change one part.
    private struct RawCard {
        var fields: [String: JSONValue]
        var components: [[String: JSONValue]]

        var json: JSONValue {
            var out = fields
            out["components"] = .array(components.map { .object($0) })
            return .object(out)
        }

        mutating func change(_ id: String, _ update: (inout [String: JSONValue]) -> Void) {
            guard let index = components.firstIndex(where: { $0["id"] == .string(id) }) else {
                return XCTFail("no component \(id)")
            }
            update(&components[index])
        }

        /// Adds the components and names them as the last children of the root.
        mutating func addToRoot(_ added: [[String: JSONValue]]) {
            components += added
            change(ChatCard.rootId) { root in
                root["children"] = .array((root["children"]?.arrayValue ?? []) + added.compactMap { $0["id"] })
            }
        }
    }

    private let goldenIds = [
        "root", "head", "summary", "stats", "passed", "failed", "box", "docs_row", "docs_icon", "docs",
        "rule", "fails", "fail_login", "fail_upload", "next", "notify", "note", "go",
    ]
    private let goldenMessage = "Continue\nNext step: Fix the failures\nTell the team: Yes"

    private func without(_ ids: String...) -> [String] {
        goldenIds.filter { !ids.contains($0) }
    }

    /// A fresh copy of the `events_card` golden card: the first 14 blocks of the catalog.
    private func goldenCard(_ name: String = "events_card") throws -> RawCard {
        let file = try FixtureLoader.load(ChatFramesFile.self, path: "frames/chat_frames.json")
        let frame = try XCTUnwrap(file.server.first { $0.name == name }?.frame)
        return try rawCard(XCTUnwrap(frame["events"]?.arrayValue?.compactMap { $0["item"]?["card"] }.first))
    }

    private func rawCard(_ card: JSONValue) throws -> RawCard {
        var fields = try XCTUnwrap(card.objectValue)
        let components = try XCTUnwrap(fields.removeValue(forKey: "components")?.arrayValue)
        return RawCard(fields: fields, components: components.compactMap(\.objectValue))
    }

    /// The golden card with the other five blocks and every option of a block, with one change.
    private func newerCard(_ update: (inout RawCard) throws -> Void = { _ in }) throws -> RawCard {
        var card = try goldenCard("events_card_more_blocks")
        try update(&card)
        return card
    }

    private struct ActionCards: Decodable {
        let cases: [ActionCard]

        struct ActionCard: Decodable {
            let name: String
            let card: JSONValue
        }
    }

    private let newerIds = [
        "root", "ready", "compare", "plans", "canary", "canary_text", "canary_ready", "blue_green",
        "blue_green_text", "blue_green_go", "share", "start", "regions", "budget", "notes", "go",
    ]
    private let newerLines = [
        "Start the rollout", "Share of users in %: 25", "Start: 2027-01-15T09:30", "Regions: US East, Frankfurt",
        "Notes: Watch the error rate. Stop at 1%.",
    ]

    /// `depth` levels: the root, then Cards one inside the other, then a Divider.
    private func nested(_ depth: Int) throws -> RawCard {
        var card = try goldenCard()
        var chain: [[String: JSONValue]] = (2..<depth).map { level in
            ["id": .string("level\(level)"), "component": "Card", "child": .string("level\(level + 1)")]
        }
        chain.append(["id": .string("level\(depth)"), "component": "Divider"])
        card.addToRoot([chain[0]])
        card.components += chain.dropFirst()
        return card
    }

    /// The ids the card draws, depth first from the root: the order the view walks.
    private func drawnIds(_ card: ChatCard?) -> [String] {
        guard let card else { return [] }
        var ids: [String] = []
        func walk(_ node: ChatCardNode) {
            ids.append(node.id)
            node.children.forEach(walk)
        }
        walk(card.root)
        return ids
    }

    /// A completed tool item that carries `card`, decoded as the timeline decodes it.
    private func toolItem(card: JSONValue) throws -> ChatToolCall {
        let item: JSONValue = [
            "id": "toolu_1", "type": "tool", "title": "Release check", "kind": "other", "status": "completed",
            "subtitle": .null, "locations": [], "input": .null, "card": card,
            "content": [["type": "text", "text": "Release check: 128 passed, 2 failed."]],
        ]
        let decoded = try WireJSON.decoder().decode(ChatItem.self, from: WireJSON.encoder().encode(item))
        guard case .tool(let call) = decoded.body else {
            throw FixtureLoaderError.caseNotFound("the item is no tool item")
        }
        return call
    }

    func testTheGoldenCardDrawsEveryBlockInTreeOrder() throws {
        let card = ChatCard(json: try goldenCard().json)

        XCTAssertEqual(drawnIds(card), goldenIds)
        XCTAssertEqual(card?.inputs.map(\.path), ["next", "notify", "note"])
        XCTAssertEqual(card?.actionMessage(buttonId: "go", values: [:]), goldenMessage)
    }

    func testACardThatFailsAsAWholeIsNotDrawnAndTheToolRowKeepsItsTextVersion() throws {
        func changed(_ update: (inout RawCard) -> Void) throws -> JSONValue {
            var card = try goldenCard()
            update(&card)
            return card.json
        }
        let cases: [(String, JSONValue)] = [
            ("not an object", "Release check"),
            ("another version", try changed { card in card.fields["version"] = "1.1" }),
            ("another catalog", try changed { card in card.fields["catalogId"] = "example.com:cards.v1" }),
            ("a block this client does not know", try changed { card in
                card.addToRoot([["id": "map", "component": "Map"]])
            }),
            // Unknown keys are ignored, but they still count against the size.
            ("over 32 KB as JSON", try changed { card in
                card.fields["notes"] = .string(String(repeating: "x", count: 33 * 1024))
            }),
            ("over 32 KB in UTF-8, under it in UTF-16 units", try changed { card in
                card.fields["notes"] = .string(String(repeating: "é", count: 17_000))
            }),
            ("a title on two lines", try changed { card in card.fields["title"] = "Release\ncheck" }),
            ("no root", try changed { card in card.change("root") { root in root["id"] = "top" } }),
            ("a root that does not parse", try changed { card in card.change("root") { root in root["children"] = [] } }),
            // It would draw an empty frame.
            ("a root whose every child is left out", try changed { card in
                card.components = [
                    ["id": "root", "component": "Column", "children": ["ghost", "bad"]],
                    ["id": "bad", "component": "Tag", "text": .string(String(repeating: "x", count: 41))],
                ]
            }),
            ("more than 60 components", try changed { card in
                for column in 0..<3 {
                    let ids = (0..<15).map { "d\(column)_\($0)" }
                    card.addToRoot([
                        ["id": .string("col\(column)"), "component": "Column", "children": .array(ids.map { .string($0) })],
                    ])
                    card.components += ids.map { ["id": .string($0), "component": "Divider"] }
                }
            }),
            ("more than 4 buttons", try changed { card in
                card.addToRoot(["b1", "b2", "b3", "b4"].map { ["id": .string($0), "component": "Button", "label": .string($0)] })
            }),
            ("more than 8,000 characters of text", try changed { card in
                card.addToRoot(["t1", "t2", "t3", "t4"].map {
                    ["id": .string($0), "component": "Text", "text": .string(String(repeating: "a", count: 2000))]
                })
            }),
            // Its text is exactly at the limit, in each field of the newer blocks: one character more is over.
            ("one character over the limit of a card with text in every newer field", try {
                let file = try FixtureLoader.load(ActionCards.self, path: "cards/actions.json")
                let fullest = try XCTUnwrap(file.cases.first { $0.name == "text_at_the_limit_of_8000" }?.card)
                var card = try rawCard(fullest)
                card.change("send") { button in button["label"] = "Send!" }
                return card.json
            }()),
            ("a second primary button", try newerCard { card in
                card.change("blue_green_go") { button in button["variant"] = "primary" }
            }.json),
        ]

        for (name, card) in cases {
            XCTAssertNil(ChatCard(json: card), name)
            let call = try toolItem(card: card)
            XCTAssertNil(call.card, name)
            // A card object it cannot draw still makes the item part of the answer, not a step.
            var isObject = false
            if case .object = card { isObject = true }
            XCTAssertEqual(call.hasCard, isObject, name)
            XCTAssertEqual(call.cardText, "Release check: 128 passed, 2 failed.", name)
        }
    }

    /// The size limit counts compact JSON in UTF-8, as the PC agent's json_size does.
    func testACardOfExactly32KBIsDrawnAndOneByteMoreIsNot() throws {
        func card(notes: String) -> JSONValue {
            [
                "version": "1.0", "catalogId": "mobaide.com:cards.v1", "title": "Notes",
                "components": [["id": "root", "component": "Divider"]], "dataModel": [:], "notes": .string(notes),
            ]
        }
        // JSONEncoder writes this card compact, and nothing in it needs an escape.
        let room = ChatCard.maxBytes - (try WireJSON.encoder().encode(card(notes: "")).count)
        let fits = String(repeating: "é", count: room / 2) + String(repeating: "x", count: room % 2)

        XCTAssertNotNil(ChatCard(json: card(notes: fits)))
        XCTAssertNil(ChatCard(json: card(notes: fits + "x")))
    }

    func testABadPartIsLeftOutAndTheRestOfTheCardIsDrawn() throws {
        let secondParent = ["root", "head", "summary", "stats", "passed", "failed", "docs", "box", "docs_row", "docs_icon"]
            + goldenIds.dropFirst(10)
        let cases: [(String, (inout RawCard) throws -> Void, [String], String)] = [
            ("a Tag that does not parse", { card in
                card.change("docs") { tag in tag["text"] = .string(String(repeating: "x", count: 41)) }
            }, without("docs"), goldenMessage),
            ("a container that does not parse, with the blocks under it", { card in
                card.change("docs_row") { row in row["children"] = [] }
            }, without("docs_row", "docs_icon", "docs"), goldenMessage),
            ("a picker with 13 options, and its line in the message", { card in
                card.change("next") { picker in
                    picker["options"] = .array((0..<13).map { ["label": .string("Option \($0)"), "value": .string("o\($0)")] })
                }
            }, without("next"), "Continue\nTell the team: Yes"),
            ("a check box with a hidden character that reorders its label", { card in
                card.change("notify") { box in box["label"] = "Tell \u{202E}maet eht" }
            }, without("notify"), "Continue\nNext step: Fix the failures"),
            ("a second component with an id already used", { card in
                card.components.append(["id": "rule", "component": "Text", "text": "Not the divider"])
            }, goldenIds, goldenMessage),
            ("a child that names no component", { card in
                card.change("root") { root in root["children"] = .array((root["children"]?.arrayValue ?? []) + ["ghost"]) }
            }, goldenIds, goldenMessage),
            ("a second parent: the first one in tree order keeps the child", { card in
                card.change("stats") { row in row["children"] = ["passed", "failed", "docs"] }
            }, secondParent, goldenMessage),
            ("a cycle", { card in
                card.change("docs_row") { row in row["children"] = ["docs_icon", "docs", "box"] }
            }, goldenIds, goldenMessage),
            ("a component that no container names", { card in
                card.components.append(["id": "lost", "component": "Divider"])
            }, goldenIds, goldenMessage),
            ("a second input on a path already used, and its line in the message", { card in
                card.change("notify") { box in box["value"] = ["@path": "/next"] }
            }, without("notify"), "Continue\nNext step: Fix the failures"),
            ("the levels past 8", { card in card = try self.nested(9) },
             goldenIds + ["level2", "level3", "level4", "level5", "level6", "level7", "level8"], goldenMessage),
        ]

        for (name, update, drawn, message) in cases {
            var raw = try goldenCard()
            try update(&raw)

            let card = ChatCard(json: raw.json)

            XCTAssertEqual(drawnIds(card), drawn, name)
            XCTAssertEqual(card.map { Set($0.blocks.keys) }, Set(drawn), name)
            XCTAssertEqual(card?.actionMessage(buttonId: "go", values: [:]), message, name)
        }
    }

    func testABadNewerBlockIsLeftOutAndTheRestOfTheCardIsDrawn() throws {
        func ids(without out: String...) -> [String] { newerIds.filter { !out.contains($0) } }
        func lines(without label: String) -> [String] { newerLines.filter { !$0.hasPrefix("\(label):") } }
        let tabsIds = Array(newerIds[3..<10])
        let cases: [(String, (inout RawCard) throws -> Void, [String], [String])] = [
            ("the golden card", { _ in }, newerIds, newerLines),
            ("a slider whose steps do not divide its range", { card in
                card.change("share") { slider in slider["steps"] = 7 }
            }, ids(without: "share"), lines(without: "Share of users in %")),
            ("a slider over 100 wide without steps", { card in
                card.change("share") { slider in
                    slider["max"] = 101
                    slider["steps"] = nil
                }
            }, ids(without: "share"), lines(without: "Share of users in %")),
            ("a slider with an end that is no whole number", { card in
                card.change("share") { slider in slider["min"] = 0.5 }
            }, ids(without: "share"), lines(without: "Share of users in %")),
            ("an input for neither a date nor a time", { card in
                card.change("start") { input in
                    input["enableDate"] = false
                    input["enableTime"] = false
                }
            }, ids(without: "start"), lines(without: "Start")),
            ("more than 12 options without a search field", { card in
                card.change("regions") { picker in picker["filterable"] = false }
            }, ids(without: "regions"), lines(without: "Regions")),
            ("a progress over 100", { card in
                card.change("ready") { bar in bar["percent"] = 101 }
            }, ids(without: "ready"), newerLines),
            ("a table row with a cell too few", { card in
                card.change("compare") { table in table["rows"] = [["Canary", "2 days", "Low", ""], ["Blue-green"]] }
            }, ids(without: "compare"), newerLines),
            ("a table with a blank header", { card in
                card.change("compare") { table in table["columns"] = ["Plan", " ", "Risk", "Rollback"] }
            }, ids(without: "compare"), newerLines),
            ("a Tabs with one tab, with the blocks under it", { card in
                card.change("plans") { tabs in tabs["tabs"] = [["title": "Canary", "child": "canary"]] }
            }, newerIds.filter { !tabsIds.contains($0) }, newerLines),
            ("a tab whose block is left out", { card in
                card.change("canary") { column in column["children"] = [] }
            }, ids(without: "canary", "canary_text", "canary_ready"), newerLines),
            // A tap would send a value the user does not see.
            ("an input and a Tabs under a tab, at any depth", { card in
                card.change("canary") { column in column["children"] = ["canary_text", "canary_ready", "box", "inner"] }
                card.components += [
                    ["id": "box", "component": "Card", "child": "ask"],
                    ["id": "ask", "component": "CheckBox", "label": "Hidden", "value": ["@path": "/ask"]],
                    ["id": "inner", "component": "Tabs",
                     "tabs": [["title": "A", "child": "line"], ["title": "B", "child": "line2"]]],
                    ["id": "line", "component": "Divider"],
                    ["id": "line2", "component": "Divider"],
                ]
            }, newerIds[..<7] + ["box"] + newerIds[7...], newerLines),
        ]

        for (name, update, drawn, lines) in cases {
            let card = ChatCard(json: try newerCard(update).json)

            XCTAssertEqual(drawnIds(card), drawn, name)
            XCTAssertEqual(card?.actionMessage(buttonId: "go", values: [:]), lines.joined(separator: "\n"), name)
        }
    }

    func testEveryNewerTextFieldTakesOnlyOneLineOfPlainText() throws {
        let tabsIds = Array(newerIds[3..<10])
        for text: JSONValue in ["See https://example.com", "Cancel \u{202E}teleD", "Two\nlines"] {
            let fields: [(String, String, (inout [String: JSONValue]) -> Void, [String])] = [
                ("Slider label", "share", { $0["label"] = text }, ["share"]),
                ("DateTimeInput label", "start", { $0["label"] = text }, ["start"]),
                ("Progress label", "ready", { $0["label"] = text }, ["ready"]),
                ("header", "compare", { $0["columns"] = ["Plan", text, "Risk", "Rollback"] }, ["compare"]),
                ("cell", "compare", { $0["rows"] = [["Canary", "2 days", "Low", text]] }, ["compare"]),
                ("tab title", "plans", {
                    $0["tabs"] = [["title": "Canary", "child": "canary"], ["title": text, "child": "blue_green"]]
                }, tabsIds),
            ]
            for (name, id, update, out) in fields {
                let card = ChatCard(json: try newerCard { $0.change(id, update) }.json)
                XCTAssertEqual(drawnIds(card), newerIds.filter { !out.contains($0) }, "\(name): \(text)")
            }
            // A hint is not worth the field: only the hint goes.
            let card = try XCTUnwrap(ChatCard(json: newerCard { $0.change("budget") { $0["placeholder"] = text } }.json))
            XCTAssertEqual(drawnIds(card), newerIds)
            guard case .textField(let budget)? = card.blocks["budget"]?.kind else { return XCTFail("budget is no field") }
            XCTAssertNil(budget.placeholder)
            XCTAssertEqual(budget.variant, .number)
        }
    }

    func testTheNewerInputsStartOnlyFromValuesTheyCanHold() throws {
        let cases: [(String, JSONValue, [ChatCardValue])] = [
            (
                "values that fit",
                ["share": 100, "start": "2028-02-29T00:00", "budget": "-2.50", "notes": "One\ntwo"],
                [.number(100), .text("2028-02-29T00:00"), .choices([]), .text("-2.50"), .text("One\ntwo")]
            ),
            (
                "a number between two stops, a day that does not exist, no decimal number and a URL",
                ["share": 27, "start": "2027-02-29T09:30", "budget": "2,5", "notes": "One\nhttps://example.com"],
                [.number(0), .text(""), .choices([]), .text(""), .text("")]
            ),
            (
                "a number past the end, a date with no time, a number that is no text",
                ["share": 105, "start": "2027-01-15", "budget": 5, "notes": .string(String(repeating: "x", count: 2001))],
                [.number(0), .text(""), .choices([]), .text(""), .text("")]
            ),
        ]

        for (name, dataModel, starts) in cases {
            let card = ChatCard(json: try newerCard { $0.fields["dataModel"] = dataModel }.json)
            XCTAssertEqual(card?.inputs.map(\.start), starts, name)
        }
    }

    /// The date picker works on a Date. The text it gives back must be the text
    /// it got, also for an hour that a clock change skips in the device's zone.
    func testTheDatePickerKeepsTheWallClockTime() {
        let cases: [(date: Bool, time: Bool, text: String)] = [
            (true, false, "2028-02-29"),
            (false, true, "00:05"),
            (true, true, "2027-03-14T02:30"),
            (true, true, "2027-03-28T02:30"),
            (true, true, "0099-12-31T23:59"),
        ]
        for (hasDate, hasTime, text) in cases {
            let input = ChatCardDateTimeInput(label: "Start", hasDate: hasDate, hasTime: hasTime, path: "start")
            XCTAssertEqual(ChatCardWallClock.date(text, input).map { ChatCardWallClock.text($0, input) }, text)
        }
    }

    @MainActor
    func testALongTableCellWrapsAndItsRowGrows() throws {
        func height(ofTableWith text: String) throws -> CGFloat {
            let table: JSONValue = [
                "id": "root", "component": "Table", "columns": ["Suite", "Result"],
                "rows": .array([.array([.string(text), "ok"])]),
            ]
            let json = try newerCard { $0.components = [table.objectValue ?? [:]] }.json
            let view = ChatCardView(
                itemId: "toolu_1", card: try XCTUnwrap(ChatCard(json: json)), text: "", state: ChatCardState(),
                enabled: true, onPress: { _ in }
            )
            return UIHostingController(rootView: view).sizeThatFits(in: CGSize(width: 390, height: 2_000)).height
        }

        // 80 characters, the most a cell can have, need more than the 280 points of a line.
        let long = try height(ofTableWith: String(repeating: "eight ch ", count: 8) + "eight ch")

        XCTAssertGreaterThan(long, try height(ofTableWith: "short") + 10)
    }

    func testAFilterShowsTheOptionsWithThatTextInTheLabelInAnyCase() throws {
        let card = try XCTUnwrap(ChatCard(json: newerCard().json))
        guard case .choicePicker(let picker)? = card.blocks["regions"]?.kind else { return XCTFail("regions is no picker") }

        XCTAssertEqual(picker.options(matching: " TO ").map(\.label), ["Stockholm", "Tokyo", "Cape Town"])
        XCTAssertEqual(picker.options(matching: "mars"), [])
        XCTAssertEqual(picker.options(matching: " ").count, 14)
    }

    func testTheFirstOfTwoComponentsWithOneIdIsKeptAndARootNeedsNoChildrenOfItsOwn() throws {
        var duplicate = try goldenCard()
        duplicate.components.append(["id": "rule", "component": "Text", "text": "Not the divider"])
        XCTAssertEqual(ChatCard(json: duplicate.json)?.blocks["rule"]?.kind, .divider)

        let single = ChatCard(json: [
            "version": "1.0", "catalogId": "mobaide.com:cards.v1", "title": "Tests",
            "components": [["id": "root", "component": "Text", "text": "All 128 tests pass."]], "dataModel": [:],
        ])
        XCTAssertEqual(drawnIds(single), ["root"])

        XCTAssertEqual(
            Array(drawnIds(ChatCard(json: try nested(8).json)).suffix(7)),
            ["level2", "level3", "level4", "level5", "level6", "level7", "level8"]
        )
    }

    func testAnUnknownVariantToneOrLevelTakesItsDefaultAndABadDescriptionIsDropped() throws {
        var raw = try goldenCard()
        raw.change("head") { heading in heading["level"] = 7 }
        raw.change("summary") { text in text["variant"] = "huge" }
        raw.change("passed") { stat in stat["tone"] = "great" }
        raw.change("next") { picker in picker["variant"] = "dropdown" }
        raw.change("notify") { box in
            box["@accessibility"] = ["label": "Tell them", "description": .string(String(repeating: "x", count: 200))]
        }

        let card = try XCTUnwrap(ChatCard(json: raw.json))

        XCTAssertEqual(card.blocks["head"]?.kind, .heading("Release check", level: 2))
        XCTAssertEqual(card.blocks["summary"]?.kind, .text("The build is **green**, but two tests fail.", caption: false))
        XCTAssertEqual(card.blocks["passed"]?.kind, .stat(text: "128", label: "Passed", tone: .neutral))
        guard case .choicePicker(let picker)? = card.blocks["next"]?.kind else { return XCTFail("next is no picker") }
        XCTAssertFalse(picker.multiple)
        XCTAssertEqual(card.blocks["notify"]?.accessibility, ChatCardAccessibility(label: "Tell them", description: nil))
    }

    func testOnlyStartValuesTheInputsCanHoldAreTaken() throws {
        let cases: [(String, JSONValue, String)] = [
            (
                "one known option of a single choice, a non-boolean check and a field on one line",
                ["next": ["nope", "ship", "fix"], "notify": "yes", "note": "Ship it\nnow"],
                "Continue\nNext step: Ship anyway\nTell the team: No\nNote: Ship it now"
            ),
            (
                "no start value for a field with a hidden character",
                ["next": "fix", "notify": true, "note": "Ship \u{202E}it"],
                "Continue\nNext step: None\nTell the team: Yes"
            ),
        ]

        for (name, dataModel, text) in cases {
            var raw = try goldenCard()
            raw.fields["dataModel"] = dataModel
            XCTAssertEqual(ChatCard(json: raw.json)?.actionMessage(buttonId: "go", values: [:]), text, name)
        }
    }

    /// Card text has no links: a link or an image is drawn as plain text, also
    /// when the same text was drawn with links before (the render cache).
    @MainActor
    func testCardMarkdownDrawsLinksAndImagesAsPlainText() {
        let source = "See [the docs](https://example.com/docs) and ![the map](https://example.com/map.png)"
        XCTAssertTrue(MarkdownInline.render(source).runs.contains { $0.link != nil })

        let plain = MarkdownInline.render(source, links: false)

        XCTAssertFalse(plain.runs.contains { $0.link != nil || $0.imageURL != nil })
        XCTAssertEqual(String(plain.characters), "See the docs and the map")
    }
}
