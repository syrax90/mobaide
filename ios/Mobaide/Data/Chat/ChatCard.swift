import Foundation

/// A rich-answer card decoded into the tree the card view draws. A card-level
/// failure gives no card (the row shows the text version), a bad component is
/// left out with its subtree, and so is an input or a Tabs under a Tabs; a bad
/// child reference (missing, second parent, cycle, too deep) leaves out only
/// that child.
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
    static let maxPrimaryButtons = 1
    static let maxTitle = 80
    static let maxLabel = 120
    /// The text of a Tag and of a Stat, and the title of a tab.
    static let maxShortText = 40
    static let maxTextBlock = 2000
    static let maxTotalText = 8000
    static let minOptions = 2
    static let maxOptions = 12
    static let maxFilterableOptions = 30
    static let maxFieldValue = 500
    static let maxLongFieldValue = 2000
    /// The stops of a Slider after the first one.
    static let maxSteps = 100
    static let maxSliderNumber = 1_000_000_000
    static let tabCount = 2...6
    static let columnCount = 2...5
    static let rowCount = 1...15
    /// Of a header and of a cell of a Table.
    static let maxCell = 80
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
        guard case .button(let label, _)? = blocks[buttonId]?.kind else { return nil }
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
    let chips: Bool
    let filterable: Bool
    let options: [ChatCardOption]
    let path: String

    /// The options whose label holds filter, in any case.
    func options(matching filter: String) -> [ChatCardOption] {
        let wanted = filter.trimmingCharacters(in: .whitespacesAndNewlines)
        guard filterable, !wanted.isEmpty else { return options }
        return options.filter { $0.label.range(of: wanted, options: .caseInsensitive) != nil }
    }
}

struct ChatCardTextInput: Equatable, Sendable {
    enum Variant: String, Equatable, Sendable {
        case shortText, longText, number
    }

    let label: String
    let variant: Variant
    /// A hint in the empty field: never a value, never sent.
    let placeholder: String?
    let path: String

    /// Characters the user can type.
    var limit: Int { variant == .longText ? ChatCard.maxLongFieldValue : ChatCard.maxFieldValue }
}

struct ChatCardSlider: Equatable, Sendable {
    let label: String
    let min: Int
    let max: Int
    /// The number of equal parts between the ends; nil makes every whole number a stop.
    let steps: Int?
    let path: String

    /// The distance between two stops.
    var step: Int { steps.map { (max - min) / $0 } ?? 1 }

    /// value when it is a stop, else the lowest one.
    func stop(_ value: Int?) -> Int {
        guard let value, (min...max).contains(value), (value - min).isMultiple(of: step) else { return min }
        return value
    }
}

struct ChatCardDateTimeInput: Equatable, Sendable {
    let label: String
    let hasDate: Bool
    let hasTime: Bool
    let path: String

    /// text when it is in the one form of the flags and names a real date.
    func valid(_ text: String) -> String? {
        let parts = text.split(separator: "T", omittingEmptySubsequences: false)
        let valid: Bool
        switch (hasDate, hasTime) {
        case (true, true): valid = parts.count == 2 && ChatCardText.isDate(parts[0]) && ChatCardText.isTime(parts[1])
        case (true, false): valid = ChatCardText.isDate(text[...])
        default: valid = ChatCardText.isTime(text[...])
        }
        return valid ? text : nil
    }
}

struct ChatCardTab: Equatable, Sendable {
    let title: String
    let child: String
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
        case button(label: String, primary: Bool)
        case choicePicker(ChatCardChoicePicker)
        case checkBox(label: String, path: String)
        case textField(ChatCardTextInput)
        case stat(text: String, label: String, tone: ChatCardTone)
        case tag(text: String, tone: ChatCardTone)
        case slider(ChatCardSlider)
        case dateTime(ChatCardDateTimeInput)
        case tabs([ChatCardTab])
        case progress(label: String, percent: Int, tone: ChatCardTone)
        /// Every row has one cell per column.
        case table(columns: [String], rows: [[String]])
    }

    let id: String
    let accessibility: ChatCardAccessibility?
    let kind: Kind

    var childIds: [String] {
        switch kind {
        case .row(let children), .column(let children), .list(let children): return children
        case .card(let child): return [child]
        case .tabs(let tabs): return tabs.map(\.child)
        default: return []
        }
    }

    var isTabs: Bool {
        if case .tabs = kind { return true }
        return false
    }

    /// The path an input is bound to; nil for a block that is no input.
    var inputPath: String? {
        switch kind {
        case .checkBox(_, let path): return path
        case .textField(let field): return field.path
        case .choicePicker(let picker): return picker.path
        case .slider(let slider): return slider.path
        case .dateTime(let input): return input.path
        default: return nil
        }
    }
}

/// What the user set on one input: a CheckBox flag, a TextField's text, the
/// chosen option values of a ChoicePicker, the number of a Slider, or the date
/// and time of a DateTimeInput as text, empty while it is unset.
enum ChatCardValue: Equatable, Sendable {
    case flag(Bool)
    case text(String)
    case choices([String])
    case number(Int)
}

struct ChatCardInput: Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        case checkBox
        case textField
        case choice(ChatCardChoicePicker)
        case slider(ChatCardSlider)
        case dateTime(ChatCardDateTimeInput)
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
        case .slider(let slider):
            guard case .number(let number) = value else { return String(slider.min) }
            return String(slider.stop(number))
        case .dateTime(let input):
            guard case .text(let text) = value else { return nil }
            return input.valid(text)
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
        "Slider", "DateTimeInput", "Tabs", "Progress", "Table",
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
        var primaryButtons = 0
        var textSize = 0
        for entry in components {
            if case .object(let fields) = entry, case .string(let name)? = fields["component"],
               !Self.blockNames.contains(name) {
                return nil
            }
            guard let block = ChatCardBlock(json: entry), parsed[block.id] == nil else { continue }
            parsed[block.id] = block
            if case .button(_, let primary) = block.kind {
                buttons += 1
                if primary { primaryButtons += 1 }
            }
            textSize += block.textSize
        }
        let dataModel: [String: JSONValue]
        if case .object(let model)? = raw["dataModel"] { dataModel = model } else { dataModel = [:] }
        for case .string(let value) in dataModel.values {
            textSize += value.unicodeScalars.count
        }
        guard buttons <= Self.maxButtons, primaryButtons <= Self.maxPrimaryButtons, textSize <= Self.maxTotalText,
              let rootBlock = parsed[Self.rootId]
        else { return nil }

        var drawn: [String: ChatCardBlock] = [:]
        var inputs: [ChatCardInput] = []
        var paths: Set<String> = []
        func build(_ block: ChatCardBlock, depth: Int, inTabs: Bool) -> ChatCardNode {
            drawn[block.id] = block
            if let input = ChatCardInput(block: block, dataModel: dataModel) {
                paths.insert(input.path)
                inputs.append(input)
            }
            var nodes: [ChatCardNode] = []
            let underTabs = inTabs || block.isTabs
            if depth < Self.maxDepth {
                for id in block.childIds {
                    // Unknown or already drawn: a missing child, a second parent or a cycle.
                    guard let child = parsed[id], drawn[id] == nil else { continue }
                    if let path = child.inputPath, paths.contains(path) { continue }
                    // A tap sends what the user sees, and only one tab is seen at a time.
                    if underTabs, child.inputPath != nil || child.isTabs { continue }
                    nodes.append(build(child, depth: depth + 1, inTabs: underTabs))
                }
            }
            return ChatCardNode(block: block, children: nodes)
        }
        let root = build(rootBlock, depth: 1, inTabs: false)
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
        let plainLabel = { ChatCardText.plain(fields["label"], max: ChatCard.maxLabel) }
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
            kind = .button(label: text, primary: fields["variant"] == .string("primary"))
        case "ChoicePicker":
            guard let text = label(), let path = ChatCardText.binding(fields["value"]),
                  let options = Self.options(fields["options"], filterable: fields["filterable"] == .bool(true))
            else { return nil }
            kind = .choicePicker(ChatCardChoicePicker(
                label: text,
                multiple: fields["variant"] == .string("multipleSelection"),
                chips: fields["displayStyle"] == .string("chips"),
                filterable: fields["filterable"] == .bool(true),
                options: options,
                path: path
            ))
        case "CheckBox":
            guard let text = label(), let path = ChatCardText.binding(fields["value"]) else { return nil }
            kind = .checkBox(label: text, path: path)
        case "TextField":
            guard let text = label(), let path = ChatCardText.binding(fields["value"]) else { return nil }
            var variant = ChatCardTextInput.Variant.shortText
            if case .string(let raw)? = fields["variant"] { variant = .init(rawValue: raw) ?? .shortText }
            kind = .textField(ChatCardTextInput(
                label: text,
                variant: variant,
                placeholder: ChatCardText.plain(fields["placeholder"], max: ChatCard.maxLabel),
                path: path
            ))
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
        case "Slider":
            guard let text = plainLabel(), let slider = Self.slider(fields, label: text) else { return nil }
            kind = .slider(slider)
        case "DateTimeInput":
            let hasDate = fields["enableDate"] == .bool(true)
            let hasTime = fields["enableTime"] == .bool(true)
            guard let text = plainLabel(), let path = ChatCardText.binding(fields["value"]), hasDate || hasTime else {
                return nil
            }
            kind = .dateTime(ChatCardDateTimeInput(label: text, hasDate: hasDate, hasTime: hasTime, path: path))
        case "Tabs":
            guard let tabs = Self.tabs(fields["tabs"]) else { return nil }
            kind = .tabs(tabs)
        case "Progress":
            guard let text = plainLabel(), let percent = ChatCardText.whole(fields["percent"]),
                  (0...100).contains(percent)
            else { return nil }
            kind = .progress(label: text, percent: percent, tone: Self.tone(fields["tone"]))
        case "Table":
            guard let columns = ChatCardText.cells(fields["columns"], blank: false),
                  ChatCard.columnCount.contains(columns.count),
                  case .array(let entries)? = fields["rows"], ChatCard.rowCount.contains(entries.count)
            else { return nil }
            let rows = entries.compactMap { ChatCardText.cells($0, blank: true) }
            guard rows.count == entries.count, rows.allSatisfy({ $0.count == columns.count }) else { return nil }
            kind = .table(columns: columns, rows: rows)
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
        guard let level = ChatCardText.whole(value), (1...3).contains(level) else { return 2 }
        return level
    }

    /// The stops must be whole numbers: steps divides the range evenly.
    static func slider(_ fields: [String: JSONValue], label: String) -> ChatCardSlider? {
        let ends = -ChatCard.maxSliderNumber...ChatCard.maxSliderNumber
        guard let path = ChatCardText.binding(fields["value"]),
              let min = fields["min"] == nil ? 0 : ChatCardText.whole(fields["min"]), ends.contains(min),
              let max = ChatCardText.whole(fields["max"]), ends.contains(max), min < max
        else { return nil }
        guard fields["steps"] != nil else {
            guard max - min <= ChatCard.maxSteps else { return nil }
            return ChatCardSlider(label: label, min: min, max: max, steps: nil, path: path)
        }
        guard let steps = ChatCardText.whole(fields["steps"]), (1...ChatCard.maxSteps).contains(steps),
              (max - min).isMultiple(of: steps)
        else { return nil }
        return ChatCardSlider(label: label, min: min, max: max, steps: steps, path: path)
    }

    static func tabs(_ value: JSONValue?) -> [ChatCardTab]? {
        guard case .array(let entries)? = value, ChatCard.tabCount.contains(entries.count) else { return nil }
        var tabs: [ChatCardTab] = []
        for entry in entries {
            guard case .object(let fields) = entry,
                  let title = ChatCardText.plain(fields["title"], max: ChatCard.maxShortText),
                  let child = ChatCardText.name(fields["child"])
            else { return nil }
            tabs.append(ChatCardTab(title: title, child: child))
        }
        return tabs
    }

    static func tone(_ value: JSONValue?) -> ChatCardTone {
        guard case .string(let raw)? = value else { return .neutral }
        return ChatCardTone(rawValue: raw) ?? .neutral
    }

    /// Option values and labels must each be unique.
    static func options(_ value: JSONValue?, filterable: Bool) -> [ChatCardOption]? {
        let most = filterable ? ChatCard.maxFilterableOptions : ChatCard.maxOptions
        guard case .array(let entries)? = value, (ChatCard.minOptions...most).contains(entries.count) else {
            return nil
        }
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
        case .button(let label, _), .checkBox(let label, _), .progress(let label, _, _): size = count(label)
        case .textField(let field): size = count(field.label) + count(field.placeholder)
        case .slider(let slider): size = count(slider.label)
        case .dateTime(let input): size = count(input.label)
        case .tabs(let tabs): size = tabs.reduce(0) { $0 + count($1.title) }
        case .table(let columns, let rows): size = (columns + rows.joined()).reduce(0) { $0 + count($1) }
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
        case .textField(let field):
            var start = ""
            if case .string(let text)? = dataModel[field.path], text.unicodeScalars.count <= field.limit,
               ChatCardText.isSafe(text), !ChatCardText.hasURL(text),
               field.variant != .number || ChatCardText.isDecimal(text) {
                start = field.variant == .longText ? text : ChatCardText.oneLine(text)
            }
            self.init(path: field.path, label: field.label, kind: .textField, start: .text(start))
        case .slider(let slider):
            self.init(
                path: slider.path,
                label: slider.label,
                kind: .slider(slider),
                start: .number(slider.stop(ChatCardText.whole(dataModel[slider.path])))
            )
        case .dateTime(let input):
            var start = ""
            if case .string(let text)? = dataModel[input.path] { start = input.valid(text) ?? "" }
            self.init(path: input.path, label: input.label, kind: .dateTime(input), start: .text(start))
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
    /// Text of at most max code points with none of the unsafe characters, not
    /// blank unless blank allows it; oneLine also refuses line breaks.
    static func shown(_ value: JSONValue?, max: Int, oneLine: Bool, blank: Bool = false) -> String? {
        // The unit bound first: it keeps the count below cheap on any input.
        guard case .string(let text)? = value, text.utf16.count <= max * 2,
              text.unicodeScalars.count <= max,
              blank || !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              isSafe(text),
              !oneLine || !text.unicodeScalars.contains(where: { $0 == "\n" || $0 == "\r" })
        else { return nil }
        return text
    }

    /// One line without a URL, as the checker asks of every text. The blocks of
    /// the first catalog do not use it: they draw a URL as plain text.
    static func plain(_ value: JSONValue?, max: Int, blank: Bool = false) -> String? {
        guard let text = shown(value, max: max, oneLine: true, blank: blank), !hasURL(text) else { return nil }
        return text
    }

    /// The headers or one row of a Table.
    static func cells(_ value: JSONValue?, blank: Bool) -> [String]? {
        guard case .array(let entries)? = value, entries.count <= ChatCard.columnCount.upperBound else { return nil }
        let cells = entries.compactMap { plain($0, max: ChatCard.maxCell, blank: blank) }
        return cells.count == entries.count ? cells : nil
    }

    /// A whole number, written with or without a zero fraction.
    static func whole(_ value: JSONValue?) -> Int? {
        switch value {
        case .int(let number)?: return number
        case .double(let number)?: return Int(exactly: number)
        default: return nil
        }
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

    /// What the checker takes for a URL, once the invisible format marks are out of the text.
    static func hasURL(_ text: String) -> Bool {
        let visible = String(String.UnicodeScalarView(text.unicodeScalars.filter {
            $0.properties.generalCategory != .format
        }))
        return matches(visible, urlPattern, options: [.regularExpression, .caseInsensitive])
    }

    private static let urlPattern = #"[a-z][a-z0-9+.\-]{1,31}://"#
        + #"|(?<![a-z])(?:www\.[a-z0-9\-]|(?:mailto|javascript|vbscript):\S|data:[a-z]+/[a-z0-9.+\-]+[;,])"#

    private static func matches(_ text: String, _ pattern: String, options: String.CompareOptions) -> Bool {
        text.range(of: pattern, options: options) != nil
    }

    static func isDecimal(_ text: String) -> Bool {
        matches(text, #"\A-?[0-9]+(?:\.[0-9]+)?\z"#, options: .regularExpression)
    }

    /// HH:mm
    static func isTime(_ text: Substring) -> Bool {
        matches(String(text), #"\A(?:[01][0-9]|2[0-3]):[0-5][0-9]\z"#, options: .regularExpression)
    }

    /// YYYY-MM-DD, and a day that the month has.
    static func isDate(_ text: Substring) -> Bool {
        guard matches(String(text), #"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\z"#, options: .regularExpression) else {
            return false
        }
        let parts = text.split(separator: "-").compactMap { Int($0) }
        let (year, month, day) = (parts[0], parts[1], parts[2])
        guard year >= 1, (1...12).contains(month) else { return false }
        let leap = year.isMultiple(of: 4) && (!year.isMultiple(of: 100) || year.isMultiple(of: 400))
        let days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        return (1...days[month - 1]).contains(day)
    }

    /// Each line break (CRLF, CR or LF) made a space.
    static func oneLine(_ text: String) -> String {
        text.replacingOccurrences(of: "\r\n", with: " ")
            .replacingOccurrences(of: "\r", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
    }

    /// How much of inserted a field of at most limit code points takes when it
    /// replaces range of text.
    static func room(for inserted: String, replacing range: NSRange, in text: String, limit: Int) -> String {
        let removed = Range(range, in: text).map { text[$0].unicodeScalars.count } ?? 0
        return prefix(inserted, codePoints: max(limit - text.unicodeScalars.count + removed, 0))
    }

    /// The part of next, an edit of old, that is over limit code points: the
    /// end of what was put in, so that the text around it stays. What was put
    /// in can look like the text next to it, so caret tells where it ends. nil
    /// when next fits.
    static func excess(in next: String, after old: String, caret: Int, limit: Int) -> NSRange? {
        let from = Array(old.unicodeScalars)
        let to = Array(next.unicodeScalars)
        let over = to.count - limit
        guard over > 0 else { return nil }
        let head = zip(from, to).prefix { $0 == $1 }.count
        let tail = zip(from.reversed(), to.reversed()).prefix { $0 == $1 }.count
        let place = String(decoding: next.utf16.prefix(caret), as: UTF16.self).unicodeScalars.count
        let start = min(head, max(place - (to.count - from.count), from.count - tail))
        let end = to.count - min(tail, from.count - start)
        let cut = max(end - over, start)
        func units(_ scalars: ArraySlice<Unicode.Scalar>) -> Int { scalars.reduce(0) { $0 + UTF16.width($1) } }
        return NSRange(location: units(to[..<cut]), length: units(to[cut..<end]))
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
