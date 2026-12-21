import Foundation

/// A rich-answer card decoded into the tree the card view draws. A card-level
/// failure gives no card (the row shows the text version), a bad component is
/// left out with its subtree, and a bad child reference (missing, second
/// parent, cycle, too deep) leaves out only that child.
struct ChatCard: Equatable, Sendable {
    static let version = "1.0"
    static let catalogId = "mobaide.com:cards.v1"
    static let rootId = "root"
    /// The root is level 1.
    static let maxDepth = 8
    /// Of the card as compact JSON in UTF-8.
    static let maxBytes = 32 * 1024
    static let maxComponents = 60
    static let maxChildren = 20
    static let maxButtons = 4
    static let maxTitle = 80
    static let maxLabel = 120
    /// The text of a Tag and of a Stat.
    static let maxShortText = 40
    static let maxTextBlock = 2000
    static let maxTotalText = 8000
    static let minOptions = 2
    static let maxOptions = 12
    static let maxFieldValue = 500
    /// Of a component id, a path name and an option value, in UTF-16 units.
    static let maxName = 64
    /// Of the message a tap sends, in code points.
    static let maxMessage = 4000

    let title: String
    let root: ChatCardNode
    /// The inputs that are drawn, in tree order: depth first from the root, children in order.
    let inputs: [ChatCardInput]
    /// The drawn blocks by id.
    let blocks: [String: ChatCardBlock]

    /// The start value of the input bound to path, nil for a path no drawn input has.
    func startValue(_ path: String) -> ChatCardValue? {
        inputs.first { $0.path == path }?.start
    }

    /// The text of the prompt a tap on the Button buttonId sends (PROTOCOL.md
    /// "Action message rule"). An input that values does not name keeps its
    /// start value. Nil when no drawn Button has that id.
    func actionMessage(buttonId: String, values: [String: ChatCardValue]) -> String? {
        guard case .button(let label)? = blocks[buttonId]?.kind else { return nil }
        var lines = [label]
        for input in inputs {
            if let shown = input.shown(values[input.path] ?? input.start) {
                lines.append("\(input.label): \(shown)")
            }
        }
        return ChatCardText.prefix(lines.joined(separator: "\n"), codePoints: Self.maxMessage)
    }
}

struct ChatCardNode: Equatable, Sendable, Identifiable {
    let block: ChatCardBlock
    /// The children that are drawn, in order; empty for a block that holds none.
    let children: [ChatCardNode]

    var id: String { block.id }
}

/// The @accessibility of a component: label replaces its visible text for VoiceOver.
struct ChatCardAccessibility: Equatable, Sendable {
    let label: String?
    let description: String?
}

enum ChatCardTone: String, Equatable, Sendable {
    case neutral, ok, warn, bad
}

struct ChatCardOption: Equatable, Sendable, Identifiable {
    let label: String
    let value: String

    var id: String { value }
}

struct ChatCardChoicePicker: Equatable, Sendable {
    let label: String
    let multiple: Bool
    let options: [ChatCardOption]
    let path: String
}

struct ChatCardBlock: Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        case text(String, caption: Bool)
        case heading(String, level: Int)
        case row(children: [String])
        case column(children: [String])
        case list(children: [String])
        case card(child: String)
        case divider
        /// Any name: one the client has no symbol for draws nothing. svgPath is never read.
        case icon(name: String)
        case button(label: String)
        case choicePicker(ChatCardChoicePicker)
        case checkBox(label: String, path: String)
        case textField(label: String, path: String)
        case stat(text: String, label: String, tone: ChatCardTone)
        case tag(text: String, tone: ChatCardTone)
    }

    let id: String
    let accessibility: ChatCardAccessibility?
    let kind: Kind

    var childIds: [String] {
        switch kind {
        case .row(let children), .column(let children), .list(let children): return children
        case .card(let child): return [child]
        default: return []
        }
    }

    /// The path an input is bound to; nil for a block that is no input.
    var inputPath: String? {
        switch kind {
        case .checkBox(_, let path), .textField(_, let path): return path
        case .choicePicker(let picker): return picker.path
        default: return nil
        }
    }
}

/// What the user set on one input: a CheckBox flag, a TextField's text, or
/// the chosen option values of a ChoicePicker.
enum ChatCardValue: Equatable, Sendable {
    case flag(Bool)
    case text(String)
    case choices([String])
}

struct ChatCardInput: Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        case checkBox
        case textField
        case choice(ChatCardChoicePicker)
    }

    let path: String
    let label: String
    let kind: Kind
    let start: ChatCardValue

    /// The value as the action message shows it; nil leaves the line out. A
    /// value of another kind reads as the empty value.
    func shown(_ value: ChatCardValue) -> String? {
        switch kind {
        case .checkBox:
            return value == .flag(true) ? "Yes" : "No"
        case .textField:
            guard case .text(let text) = value else { return nil }
            let line = ChatCardText.oneLine(text).trimmingCharacters(in: .whitespacesAndNewlines)
            return line.isEmpty ? nil : line
        case .choice(let picker):
            let chosen: Set<String>
            if case .choices(let values) = value { chosen = Set(values) } else { chosen = [] }
            let labels = picker.options.filter { chosen.contains($0.value) }.map(\.label)
            return labels.isEmpty ? "None" : labels.joined(separator: ", ")
        }
    }
}

extension ChatToolCall {
    /// The card's text version: the item's text parts, as the tool row shows them.
    var cardText: String {
        content.compactMap { part -> String? in
            if case .text(let text, _) = part { return text }
            return nil
        }
        .joined(separator: "\n\n")
    }
}

extension ChatItem {
    /// The card of a tool item, nil for every other item.
    var card: ChatCard? {
        if case .tool(let call) = body { return call.card }
        return nil
    }
}

// MARK: - Decoding

extension ChatCard {
    private static let blockNames: Set<String> = [
        "Text", "Heading", "Row", "Column", "List", "Card", "Divider", "Icon",
        "Button", "ChoicePicker", "CheckBox", "TextField", "Stat", "Tag",
    ]

    /// Nil when the card must not be drawn: the item then shows its text version.
    init?(json: JSONValue) {
        guard case .object(let raw) = json,
              raw["version"] == .string(Self.version),
              raw["catalogId"] == .string(Self.catalogId),
              ChatCardJSON.size(json, limit: Self.maxBytes) <= Self.maxBytes,
              let title = ChatCardText.shown(raw["title"], max: Self.maxTitle, oneLine: true),
              case .array(let components)? = raw["components"],
              (1...Self.maxComponents).contains(components.count)
        else { return nil }

        var parsed: [String: ChatCardBlock] = [:]
        var buttons = 0
        var textSize = 0
        for entry in components {
            if case .object(let fields) = entry, case .string(let name)? = fields["component"],
               !Self.blockNames.contains(name) {
                return nil
            }
            guard let block = ChatCardBlock(json: entry), parsed[block.id] == nil else { continue }
            parsed[block.id] = block
            if case .button = block.kind { buttons += 1 }
            textSize += block.textSize
        }
        let dataModel: [String: JSONValue]
        if case .object(let model)? = raw["dataModel"] { dataModel = model } else { dataModel = [:] }
        for case .string(let value) in dataModel.values {
            textSize += value.unicodeScalars.count
        }
        guard buttons <= Self.maxButtons, textSize <= Self.maxTotalText,
              let rootBlock = parsed[Self.rootId]
        else { return nil }

        var drawn: [String: ChatCardBlock] = [:]
        var inputs: [ChatCardInput] = []
        var paths: Set<String> = []
        func build(_ block: ChatCardBlock, depth: Int) -> ChatCardNode {
            drawn[block.id] = block
            if let input = ChatCardInput(block: block, dataModel: dataModel) {
                paths.insert(input.path)
                inputs.append(input)
            }
            var nodes: [ChatCardNode] = []
            if depth < Self.maxDepth {
                for id in block.childIds {
                    // Unknown or already drawn: a missing child, a second parent or a cycle.
                    guard let child = parsed[id], drawn[id] == nil else { continue }
                    if let path = child.inputPath, paths.contains(path) { continue }
                    nodes.append(build(child, depth: depth + 1))
                }
            }
            return ChatCardNode(block: block, children: nodes)
        }
        let root = build(rootBlock, depth: 1)
        // A root whose every child was left out would draw an empty frame.
        if root.children.isEmpty, !rootBlock.childIds.isEmpty { return nil }
        self.init(title: title, root: root, inputs: inputs, blocks: drawn)
    }
}

private extension ChatCardBlock {
    /// Nil for a component that does not parse on its own. Unknown keys are
    /// ignored; an unknown variant, level or tone takes its default.
    init?(json: JSONValue) {
        guard case .object(let fields) = json,
              let id = ChatCardText.name(fields["id"]),
              case .string(let component)? = fields["component"]
        else { return nil }
        let label = { ChatCardText.shown(fields["label"], max: ChatCard.maxLabel, oneLine: true) }
        let children = { ChatCardText.children(fields["children"]) }
        let kind: Kind
        switch component {
        case "Text":
            guard let text = ChatCardText.shown(fields["text"], max: ChatCard.maxTextBlock, oneLine: false) else {
                return nil
            }
            kind = .text(text, caption: fields["variant"] == .string("caption"))
        case "Heading":
            guard let text = ChatCardText.shown(fields["text"], max: ChatCard.maxLabel, oneLine: true) else {
                return nil
            }
            kind = .heading(text, level: Self.level(fields["level"]))
        case "Row":
            guard let ids = children() else { return nil }
            kind = .row(children: ids)
        case "Column":
            guard let ids = children() else { return nil }
            kind = .column(children: ids)
        case "List":
            guard let ids = children() else { return nil }
            kind = .list(children: ids)
        case "Card":
            guard let child = ChatCardText.name(fields["child"]) else { return nil }
            kind = .card(child: child)
        case "Divider":
            kind = .divider
        case "Icon":
            guard case .string(let name)? = fields["name"], name.utf16.count <= ChatCard.maxName else { return nil }
            kind = .icon(name: name)
        case "Button":
            guard let text = label() else { return nil }
            kind = .button(label: text)
        case "ChoicePicker":
            guard let text = label(), let path = ChatCardText.binding(fields["value"]),
                  let options = Self.options(fields["options"])
            else { return nil }
            kind = .choicePicker(ChatCardChoicePicker(
                label: text,
                multiple: fields["variant"] == .string("multipleSelection"),
                options: options,
                path: path
            ))
        case "CheckBox":
            guard let text = label(), let path = ChatCardText.binding(fields["value"]) else { return nil }
            kind = .checkBox(label: text, path: path)
        case "TextField":
            guard let text = label(), let path = ChatCardText.binding(fields["value"]) else { return nil }
            kind = .textField(label: text, path: path)
        case "Stat":
            guard let figure = ChatCardText.shown(fields["text"], max: ChatCard.maxShortText, oneLine: true),
                  let text = label()
            else { return nil }
            kind = .stat(text: figure, label: text, tone: Self.tone(fields["tone"]))
        case "Tag":
            guard let text = ChatCardText.shown(fields["text"], max: ChatCard.maxShortText, oneLine: true) else {
                return nil
            }
            kind = .tag(text: text, tone: Self.tone(fields["tone"]))
        default:
            return nil
        }
        self.init(id: id, accessibility: Self.accessibility(fields["@accessibility"]), kind: kind)
    }

    /// A bad @accessibility is dropped, not the component it describes.
    static func accessibility(_ value: JSONValue?) -> ChatCardAccessibility? {
        guard case .object(let fields)? = value else { return nil }
        return ChatCardAccessibility(
            label: ChatCardText.shown(fields["label"], max: ChatCard.maxLabel, oneLine: true),
            description: ChatCardText.shown(fields["description"], max: ChatCard.maxLabel, oneLine: true)
        )
    }

    static func level(_ value: JSONValue?) -> Int {
        let level: Int?
        switch value {
        case .int(let number)?: level = number
        case .double(let number)?: level = number.rounded() == number ? Int(exactly: number) : nil
        default: level = nil
        }
        guard let level, (1...3).contains(level) else { return 2 }
        return level
    }

    static func tone(_ value: JSONValue?) -> ChatCardTone {
        guard case .string(let raw)? = value else { return .neutral }
        return ChatCardTone(rawValue: raw) ?? .neutral
    }

    /// Option values and labels must each be unique.
    static func options(_ value: JSONValue?) -> [ChatCardOption]? {
        guard case .array(let entries)? = value,
              (ChatCard.minOptions...ChatCard.maxOptions).contains(entries.count)
        else { return nil }
        var options: [ChatCardOption] = []
        for entry in entries {
            guard case .object(let fields) = entry,
                  let label = ChatCardText.shown(fields["label"], max: ChatCard.maxLabel, oneLine: true),
                  let value = ChatCardText.name(fields["value"])
            else { return nil }
            options.append(ChatCardOption(label: label, value: value))
        }
        guard Set(options.map(\.value)).count == options.count, Set(options.map(\.label)).count == options.count else {
            return nil
        }
        return options
    }

    /// Characters of text the card shows, counted as the PC agent's checker counts them.
    var textSize: Int {
        func count(_ text: String?) -> Int { text?.unicodeScalars.count ?? 0 }
        var size: Int
        switch kind {
        case .text(let text, _), .heading(let text, _), .tag(let text, _): size = count(text)
        case .stat(let text, let label, _): size = count(text) + count(label)
        case .button(let label), .checkBox(let label, _), .textField(let label, _): size = count(label)
        case .choicePicker(let picker): size = count(picker.label) + picker.options.reduce(0) { $0 + count($1.label) }
        default: size = 0
        }
        return size + count(accessibility?.label) + count(accessibility?.description)
    }
}

private extension ChatCardInput {
    /// The start value from dataModel, or the empty value; nil for a block that is no input.
    init?(block: ChatCardBlock, dataModel: [String: JSONValue]) {
        switch block.kind {
        case .checkBox(let label, let path):
            self.init(path: path, label: label, kind: .checkBox, start: .flag(dataModel[path] == .bool(true)))
        case .textField(let label, let path):
            var start = ""
            if case .string(let text)? = dataModel[path], text.unicodeScalars.count <= ChatCard.maxFieldValue,
               ChatCardText.isSafe(text) {
                start = ChatCardText.oneLine(text)
            }
            self.init(path: path, label: label, kind: .textField, start: .text(start))
        case .choicePicker(let picker):
            var chosen: [String] = []
            if case .array(let values)? = dataModel[picker.path] {
                let known = Set(picker.options.map(\.value))
                for case .string(let value) in values where known.contains(value) && !chosen.contains(value) {
                    chosen.append(value)
                }
            }
            self.init(
                path: picker.path,
                label: picker.label,
                kind: .choice(picker),
                start: .choices(picker.multiple ? chosen : Array(chosen.prefix(1)))
            )
        default:
            return nil
        }
    }
}

/// The string checks of the PC agent's card checker.
enum ChatCardText {
    /// Visible text of at most max code points, not blank, with none of the
    /// unsafe characters; oneLine also refuses line breaks.
    static func shown(_ value: JSONValue?, max: Int, oneLine: Bool) -> String? {
        // The unit bound first: it keeps the count below cheap on any input.
        guard case .string(let text)? = value, text.utf16.count <= max * 2,
              text.unicodeScalars.count <= max,
              !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              isSafe(text),
              !oneLine || !text.unicodeScalars.contains(where: { $0 == "\n" || $0 == "\r" })
        else { return nil }
        return text
    }

    /// A component id, a path name or an option value: 1 to 64 UTF-16 units.
    static func name(_ value: JSONValue?) -> String? {
        guard case .string(let text)? = value, (1...ChatCard.maxName).contains(text.utf16.count) else { return nil }
        return text
    }

    static func children(_ value: JSONValue?) -> [String]? {
        guard case .array(let entries)? = value, (1...ChatCard.maxChildren).contains(entries.count) else { return nil }
        var ids: [String] = []
        for entry in entries {
            guard let id = name(entry) else { return nil }
            ids.append(id)
        }
        return ids
    }

    /// {"@path": "/name"} → name: where an input keeps its value.
    static func binding(_ value: JSONValue?) -> String? {
        guard case .object(let fields)? = value, case .string(let path)? = fields["@path"],
              path.utf16.count <= ChatCard.maxName + 1
        else { return nil }
        return name(.string(path.hasPrefix("/") ? String(path.dropFirst()) : ""))
    }

    /// No control character but tab and line breaks, no Unicode line
    /// separator, bidi override or isolate (they can reorder the words on a
    /// button), and no invisible tag character.
    static func isSafe(_ text: String) -> Bool {
        !text.unicodeScalars.contains { scalar in
            switch scalar.value {
            case 0x00...0x08, 0x0B, 0x0C, 0x0E...0x1F, 0x7F...0x9F, 0x2028...0x202E, 0x2066...0x2069,
                 0xE0000...0xE007F:
                return true
            default:
                return false
            }
        }
    }

    /// Each line break (CRLF, CR or LF) made a space.
    static func oneLine(_ text: String) -> String {
        text.replacingOccurrences(of: "\r\n", with: " ")
            .replacingOccurrences(of: "\r", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
    }

    static func prefix(_ text: String, codePoints: Int) -> String {
        let scalars = text.unicodeScalars
        guard scalars.count > codePoints else { return text }
        return String(String.UnicodeScalarView(scalars.prefix(codePoints)))
    }
}

/// Bytes of a JSON value as compact JSON in UTF-8, the measure of the card
/// size limit (the PC agent's json_size). It stops counting past limit.
enum ChatCardJSON {
    static func size(_ value: JSONValue, limit: Int) -> Int {
        var total = 0
        add(value, to: &total, limit: limit)
        return total
    }

    private static func add(_ value: JSONValue, to total: inout Int, limit: Int) {
        guard total <= limit else { return }
        switch value {
        case .null: total += 4
        case .bool(let flag): total += flag ? 4 : 5
        case .int(let number): total += String(number).utf8.count
        case .double(let number): total += String(number).utf8.count
        case .string(let text): total += stringSize(text)
        case .array(let items):
            total += 2 + max(items.count - 1, 0)
            for item in items {
                add(item, to: &total, limit: limit)
                if total > limit { return }
            }
        case .object(let fields):
            total += 2 + max(fields.count - 1, 0)
            for (key, item) in fields {
                total += stringSize(key) + 1
                add(item, to: &total, limit: limit)
                if total > limit { return }
            }
        }
    }

    private static func stringSize(_ text: String) -> Int {
        var size = 2
        for scalar in text.unicodeScalars {
            switch scalar.value {
            case 0x22, 0x5C, 0x08, 0x0C, 0x0A, 0x0D, 0x09: size += 2
            case 0x00...0x1F: size += 6
            default: size += UTF8.width(scalar)
            }
        }
        return size
    }
}
