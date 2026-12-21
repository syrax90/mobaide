import SwiftUI
import UIKit

/// A rich-answer card on a chat tool item (PROTOCOL.md "Rich answers"). Its
/// inputs stay in this app until a button is tapped; the tap sends one normal
/// message, and the card then takes no more taps in this view.
struct ChatCardView: View {
    let itemId: String
    let card: ChatCard
    /// The card's text version: the item's text parts.
    let text: String
    let state: ChatCardState
    /// The chat can send now.
    let enabled: Bool
    let onPress: (String) -> Void

    @Environment(\.mobaideColors) private var colors
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            if state.showsText {
                textVersion
            } else {
                ChatCardBlockView(
                    node: card.root,
                    scope: ChatCardScope(
                        itemId: itemId,
                        card: card,
                        state: state,
                        locked: state.sent || !enabled,
                        onPress: onPress
                    )
                )
            }
        }
        .padding(EdgeInsets(top: 2, leading: 14, bottom: 14, trailing: 14))
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(colors.bg2)
        .pixelRing(MobaideColorScheme.brand2)
        .pixelShadow(MobaideColorScheme.btnShadow)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(card.title)
        .accessibilityIdentifier("chat-card")
    }

    private var header: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) {
                title
                Spacer(minLength: 0)
                toggle
            }
            VStack(alignment: .leading, spacing: 0) {
                title
                    .padding(.top, 10)
                toggle
            }
        }
    }

    private var title: some View {
        Text(card.title)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(colors.textMuted)
            .accessibilityAddTraits(.isHeader)
    }

    private var toggle: some View {
        ChatCardLinkButton(title: state.showsText ? "Show card" : "Show as text") {
            state.showsText.toggle()
        }
        .accessibilityIdentifier("chat-card-text-toggle")
    }

    @ViewBuilder
    private var textVersion: some View {
        if text.isEmpty {
            Text("No text version.")
                .font(.body)
                .foregroundStyle(colors.textMuted)
        } else {
            VStack(alignment: .leading, spacing: 6) {
                ChatMarkdownView(text: text, cacheKey: "\(itemId)#card-text", links: false)
                ChatCardLinkButton(title: copied ? "Copied" : "Copy") {
                    Clipboard.copy(text)
                    UIImpactFeedbackGenerator(style: .light).impactOccurred()
                    copied = true
                }
                .accessibilityLabel(copied ? "Copied" : "Copy the text version")
                .task(id: copied) {
                    guard copied else { return }
                    try? await Task.sleep(for: .seconds(1.5))
                    copied = false
                }
            }
        }
    }
}

/// What every block of one card shares.
@MainActor
struct ChatCardScope {
    let itemId: String
    let card: ChatCard
    let state: ChatCardState
    let locked: Bool
    let onPress: (String) -> Void

    func value(_ path: String) -> ChatCardValue? {
        state.values[path] ?? card.startValue(path)
    }

    func set(_ path: String, _ value: ChatCardValue) {
        state.values[path] = value
    }
}

private struct ChatCardLinkButton: View {
    let title: String
    let action: () -> Void

    @Environment(\.mobaideColors) private var colors
    @Environment(\.isEnabled) private var isEnabled

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(isEnabled ? colors.accent : colors.gray)
                .frame(minWidth: 44, minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// One block and the blocks under it.
struct ChatCardBlockView: View {
    let node: ChatCardNode
    let scope: ChatCardScope

    @Environment(\.mobaideColors) private var colors

    private var block: ChatCardBlock { node.block }
    private var spoken: ChatCardAccessibility? { block.accessibility }

    var body: some View {
        switch block.kind {
        case .column:
            VStack(alignment: .leading, spacing: 10) { children }
                .frame(maxWidth: .infinity, alignment: .leading)
                .chatCardGroup(spoken)
        case .row:
            ChipFlowLayout(horizontalSpacing: 10, verticalSpacing: 10, hugsChildren: true, centersRows: true) {
                children
            }
            .chatCardGroup(spoken)
        case .list:
            VStack(alignment: .leading, spacing: 6) {
                ForEach(node.children) { child in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(verbatim: "•")
                            .font(.body)
                            .foregroundStyle(colors.textMuted)
                            .accessibilityHidden(true)
                        ChatCardBlockView(node: child, scope: scope)
                    }
                }
            }
            .chatCardGroup(spoken)
        case .card:
            VStack(alignment: .leading, spacing: 10) { children }
                .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(colors.surface)
                .pixelRing(colors.surface2)
                .chatCardGroup(spoken)
        case .divider:
            PixelDivider()
                .accessibilityHidden(true)
        case .heading(let text, let level):
            Text(text)
                .font(Self.headingFont(level))
                .foregroundStyle(colors.accent)
                .accessibilityAddTraits(.isHeader)
                .chatCardSpoken(spoken)
        case .text(let text, let caption):
            ChatMarkdownView(
                text: text,
                cacheKey: "\(scope.itemId)#card#\(block.id)",
                muted: caption,
                textStyle: caption ? .footnote : .body,
                links: false
            )
            .chatCardSpoken(spoken, replacesChildren: true)
        case .stat(let text, let label, let tone):
            VStack(alignment: .leading, spacing: 2) {
                Text(text)
                    .font(.title2.weight(.bold))
                    .foregroundStyle(Self.toneText(tone, colors))
                Text(label)
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
            }
            .padding(EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 12))
            .frame(minWidth: 104, alignment: .leading)
            .background(colors.surface)
            .pixelRing(Self.toneRing(tone, colors))
            .accessibilityElement(children: .combine)
            .chatCardSpoken(spoken)
        case .tag(let text, let tone):
            Text(text)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(Self.toneText(tone, colors))
                .padding(EdgeInsets(top: 3, leading: 9, bottom: 3, trailing: 9))
                .pixelRing(Self.toneRing(tone, colors))
                .chatCardSpoken(spoken)
        case .icon(let name):
            if let symbol = ChatCardIcons.symbol(name) {
                Image(systemName: symbol)
                    .font(.body)
                    .foregroundStyle(colors.textMuted)
                    .chatCardIconSpoken(spoken)
            }
        case .button(let label):
            Button {
                scope.onPress(block.id)
            } label: {
                Text(label)
                    .font(.body.weight(.medium))
            }
            .buttonStyle(.pixel)
            .disabled(scope.locked)
            .chatCardSpoken(spoken)
        case .checkBox(let label, let path):
            Toggle(isOn: Binding(
                get: { scope.value(path) == .flag(true) },
                set: { scope.set(path, .flag($0)) }
            )) {
                Text(label)
                    .font(.body)
                    .foregroundStyle(colors.text)
            }
            .frame(minHeight: 44)
            .disabled(scope.locked)
            .chatCardSpoken(spoken)
        case .textField(let label, let path):
            ChatCardField(label: label, path: path, spoken: spoken, scope: scope)
        case .choicePicker(let picker):
            ChatCardChoices(picker: picker, spoken: spoken, scope: scope)
        }
    }

    @ViewBuilder
    private var children: some View {
        ForEach(node.children) { child in
            ChatCardBlockView(node: child, scope: scope)
        }
    }

    /// Below the chat's own headings, as on the web.
    private static func headingFont(_ level: Int) -> Font {
        switch level {
        case 1: return .title3.weight(.bold)
        case 2: return .headline
        default: return .subheadline.weight(.semibold)
        }
    }

    private static func toneText(_ tone: ChatCardTone, _ colors: MobaideColorScheme) -> Color {
        switch tone {
        case .neutral: return colors.text
        case .ok: return colors.ok
        case .warn: return colors.warning
        case .bad: return colors.danger
        }
    }

    private static func toneRing(_ tone: ChatCardTone, _ colors: MobaideColorScheme) -> Color {
        switch tone {
        case .neutral: return colors.gray
        case .ok: return colors.ok
        case .warn: return colors.warning
        case .bad: return colors.danger
        }
    }
}

private struct ChatCardField: View {
    let label: String
    let path: String
    let spoken: ChatCardAccessibility?
    let scope: ChatCardScope

    @Environment(\.mobaideColors) private var colors
    @State private var focused = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(colors.text)
                .accessibilityHidden(true)
            ChatCardTextField(
                text: Binding(
                    get: {
                        if case .text(let text)? = scope.value(path) { return text }
                        return ""
                    },
                    set: { scope.set(path, .text($0)) }
                ),
                focused: $focused,
                label: spoken?.label ?? label,
                hint: spoken?.description,
                enabled: !scope.locked,
                textColor: UIColor(scope.locked ? colors.gray : colors.text)
            )
            .frame(minHeight: 24)
            .pixelField(isFocused: focused)
            .frame(minHeight: 44)
        }
    }
}

private struct ChatCardChoices: View {
    let picker: ChatCardChoicePicker
    let spoken: ChatCardAccessibility?
    let scope: ChatCardScope

    @Environment(\.mobaideColors) private var colors

    private var chosen: [String] {
        if case .choices(let values)? = scope.value(picker.path) { return values }
        return []
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(picker.label)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(colors.text)
                .padding(.bottom, 2)
                .chatCardSpoken(ChatCardAccessibility(label: spoken?.label, description: nil))
            ForEach(picker.options) { option in
                optionRow(option)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityHint(spoken?.description ?? "")
    }

    private func optionRow(_ option: ChatCardOption) -> some View {
        let selected = chosen.contains(option.value)
        return Button {
            if picker.multiple {
                let rest = chosen.filter { $0 != option.value }
                scope.set(picker.path, .choices(selected ? rest : rest + [option.value]))
            } else {
                scope.set(picker.path, .choices([option.value]))
            }
        } label: {
            HStack(spacing: 12) {
                Group {
                    if picker.multiple {
                        PixelCheckbox(isOn: selected)
                    } else {
                        PixelRadio(isSelected: selected)
                    }
                }
                .opacity(scope.locked ? 0.55 : 1)
                Text(option.label)
                    .font(.body)
                    .foregroundStyle(scope.locked ? colors.textMuted : colors.text)
                Spacer(minLength: 0)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(scope.locked)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

private extension View {
    /// An @accessibility label replaces the visible text for VoiceOver; the
    /// description becomes the hint. replacesChildren folds a view made of
    /// several text views into one element first.
    @ViewBuilder
    func chatCardSpoken(_ spoken: ChatCardAccessibility?, replacesChildren: Bool = false) -> some View {
        if let spoken {
            if replacesChildren, spoken.label != nil {
                accessibilityElement(children: .ignore)
                    .modifier(ChatCardSpokenModifier(spoken: spoken))
            } else {
                modifier(ChatCardSpokenModifier(spoken: spoken))
            }
        } else {
            self
        }
    }

    /// A container with an @accessibility label is a named group.
    @ViewBuilder
    func chatCardGroup(_ spoken: ChatCardAccessibility?) -> some View {
        if let label = spoken?.label {
            accessibilityElement(children: .contain)
                .accessibilityLabel(label)
                .accessibilityHint(spoken?.description ?? "")
        } else {
            self
        }
    }

    /// An icon with no label is decoration and says nothing.
    @ViewBuilder
    func chatCardIconSpoken(_ spoken: ChatCardAccessibility?) -> some View {
        if let label = spoken?.label {
            accessibilityLabel(label)
                .accessibilityHint(spoken?.description ?? "")
        } else {
            accessibilityHidden(true)
        }
    }
}

private struct ChatCardSpokenModifier: ViewModifier {
    let spoken: ChatCardAccessibility

    func body(content: Content) -> some View {
        if let label = spoken.label {
            content
                .accessibilityLabel(label)
                .accessibilityHint(spoken.description ?? "")
        } else {
            content
                .accessibilityHint(spoken.description ?? "")
        }
    }
}

/// The fixed icon set of the card catalog as SF Symbols. A name with no
/// symbol draws nothing.
enum ChatCardIcons {
    private static let symbols: [String: String] = [
        "add": "plus",
        "arrowForward": "arrow.right",
        "attachFile": "paperclip",
        "check": "checkmark",
        "close": "xmark",
        "delete": "trash",
        "download": "arrow.down.to.line",
        "edit": "pencil",
        "error": "exclamationmark.circle",
        "folder": "folder",
        "help": "questionmark.circle",
        "info": "info.circle",
        "lock": "lock",
        "play": "play",
        "refresh": "arrow.clockwise",
        "search": "magnifyingglass",
        "settings": "gearshape",
        "star": "star",
        "stop": "stop",
        "warning": "exclamationmark.triangle",
    ]

    static func symbol(_ name: String) -> String? {
        symbols[name]
    }
}
